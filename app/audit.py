"""Activity log: who did what in the app, shown to administrators in the "Dziennik" tab.

One ASGI middleware records every mutating request (POST/PUT/PATCH/DELETE) of a user or an anonymous visitor,
plus a few downloads; routes only add detail through `annotate` and a few non-request events call `record`.
The label comes from the route *template* (`/matches/{match_id}/delete`), never from the raw URL, and the
target only from whitelisted numeric path parameters, so tokens and share codes cannot reach the table.
Request bodies are never read. Writing is best effort and happens after the response was sent.
"""
from __future__ import annotations

import logging
import re
from datetime import timedelta

from fastapi import Request
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import delete, inspect as sa_inspect
from sqlalchemy.orm import Session

from app import auth, config
from app.db import SessionLocal
from app.logfilter import redact
from app.models import AuditEvent, User
from app.timeutil import utcnow

log = logging.getLogger("audit")

MUTATING = {"POST", "PUT", "PATCH", "DELETE"}

# (method, route template) -> (action, Polish label)
LABELS: dict[tuple[str, str], tuple[str, str]] = {
    ("POST", "/forgot-password"): ("auth.reset_request", "Prośba o reset hasła"),
    ("POST", "/set-password/{token}"): ("auth.password_set", "Ustawienie hasła"),
    ("POST", "/api/frontend/login"): ("auth.login_attempt", "Próba logowania"),
    ("POST", "/api/frontend/logout"): ("auth.logout", "Wylogowanie"),
    ("POST", "/unsubscribe/{token}"): ("settings.unsubscribe", "Wypisanie z powiadomień e-mail"),
    ("POST", "/join/{token}"): ("workspace.join_request", "Prośba o dołączenie do organizacji"),
    ("POST", "/join/{token}/email"): ("auth.registration_request", "Prośba o założenie konta z zaproszenia"),
    ("POST", "/register/{token}"): ("auth.register", "Założenie konta z zaproszenia"),
    ("POST", "/workspaces/{workspace_id}/invites"): ("workspace.invite_create", "Utworzenie linku z zaproszeniem"),
    ("POST", "/workspaces/{workspace_id}/invites/{invite_id}/revoke"): ("workspace.invite_revoke", "Unieważnienie linku z zaproszeniem"),
    ("POST", "/workspaces/{workspace_id}/requests/{user_id}/approve"): ("workspace.request_approve", "Zatwierdzenie prośby o dołączenie"),
    ("POST", "/workspaces/{workspace_id}/requests/{user_id}/reject"): ("workspace.request_reject", "Odrzucenie prośby o dołączenie"),
    ("POST", "/admin/users"): ("user.invite", "Zaproszenie użytkownika"),
    ("POST", "/admin/users/{user_id}/roles"): ("user.roles", "Zmiana ról użytkownika"),
    ("POST", "/admin/users/{user_id}/active"): ("user.active", "Aktywacja lub dezaktywacja konta"),
    ("POST", "/admin/users/{user_id}/invite"): ("user.link", "Nowy link do ustawienia hasła"),
    ("POST", "/admin/workspaces"): ("workspace.create", "Dodanie organizacji"),
    ("POST", "/workspaces/{workspace_id}/archive"): ("workspace.archive", "Archiwizacja organizacji"),
    ("POST", "/workspaces/{workspace_id}/restore"): ("workspace.restore", "Przywrócenie organizacji z archiwum"),
    ("POST", "/workspaces/{workspace_id}/coordinator"): ("workspace.coordinator", "Wyznaczenie koordynatora"),
    ("POST", "/workspaces/{workspace_id}/self-assessment-form"): ("workspace.self_assessment_form", "Włączenie lub wyłączenie arkusza samooceny"),
    ("POST", "/workspaces/{workspace_id}/members"): ("workspace.member_add", "Dodanie osoby do organizacji"),
    ("POST", "/workspaces/{workspace_id}/members/{user_id}/coach"): ("workspace.coach", "Nadanie lub odebranie roli szkoleniowca"),
    ("POST", "/workspaces/{workspace_id}/members/{user_id}/referee"): ("workspace.referee", "Nadanie lub odebranie roli sędziego"),
    ("POST", "/workspaces/{workspace_id}/members/{user_id}/remove"): ("workspace.member_remove", "Usunięcie osoby z organizacji"),
    ("POST", "/api/frontend/session/workspace"): ("workspace.switch", "Przełączenie organizacji"),
    ("POST", "/admin/categories"): ("category.create", "Dodanie kategorii"),
    ("POST", "/admin/categories/{category_id}/update"): ("category.update", "Zmiana kategorii"),
    ("POST", "/admin/categories/{category_id}/active"): ("category.active", "Aktywacja lub dezaktywacja kategorii"),
    ("POST", "/admin/categories/{category_id}/move"): ("category.move", "Zmiana kolejności kategorii"),
    ("POST", "/admin/categories/{category_id}/delete"): ("category.delete", "Usunięcie kategorii"),
    ("POST", "/admin/sheet-elements"): ("sheet_element.create", "Dodanie elementu arkusza"),
    ("POST", "/admin/sheet-elements/{element_id}/update"): ("sheet_element.update", "Zmiana elementu arkusza"),
    ("POST", "/admin/sheet-elements/{element_id}/active"): ("sheet_element.active", "Aktywacja lub dezaktywacja elementu arkusza"),
    ("POST", "/admin/sheet-elements/{element_id}/move"): ("sheet_element.move", "Zmiana kolejności elementów arkusza"),
    ("POST", "/admin/sheet-elements/{element_id}/delete"): ("sheet_element.delete", "Usunięcie elementu arkusza"),
    ("POST", "/admin/leagues"): ("league.create", "Dodanie ligi"),
    ("POST", "/admin/leagues/{league_id}/update"): ("league.update", "Zmiana ligi"),
    ("POST", "/admin/leagues/{league_id}/active"): ("league.active", "Aktywacja lub dezaktywacja ligi"),
    ("POST", "/admin/leagues/{league_id}/move"): ("league.move", "Zmiana kolejności lig"),
    ("POST", "/admin/leagues/{league_id}/delete"): ("league.delete", "Usunięcie ligi"),
    ("POST", "/admin/tags"): ("tag.create", "Dodanie tagu"),
    ("POST", "/admin/tags/{tag_id}/update"): ("tag.update", "Zmiana tagu"),
    ("POST", "/admin/tags/{tag_id}/move"): ("tag.move", "Zmiana kolejności tagów"),
    ("POST", "/admin/tags/{tag_id}/delete"): ("tag.delete", "Usunięcie tagu"),
    ("POST", "/admin/retention"): ("retention.save", "Zmiana okresu przechowywania nagrań"),
    ("POST", "/admin/videos/{video_id}/purge"): ("video.purge", "Usunięcie pełnego nagrania (retencja)"),
    ("POST", "/admin/retention/rejections/{rejection_id}/delete"): ("rejection.delete", "Usunięcie wpisu o odrzuconym uploadzie"),
    ("POST", "/admin/retention/rejections/clear"): ("rejection.clear", "Wyczyszczenie listy odrzuconych uploadów"),
    ("POST", "/admin/activity/uploads/cancel"): ("upload.admin_cancel", "Przerwanie wgrywania nagrania przez administratora"),
    ("POST", "/matches"): ("match.create", "Dodanie meczu"),
    ("POST", "/matches/{match_id}"): ("match.update", "Zmiana meczu"),
    ("POST", "/matches/{match_id}/delete"): ("match.delete", "Usunięcie meczu"),
    ("POST", "/videos/{video_id}/retry"): ("video.retry", "Ponowienie konwersji nagrania"),
    ("POST", "/videos/{video_id}/update"): ("video.update", "Zmiana nagrania"),
    ("POST", "/videos/{video_id}/delete"): ("video.delete", "Usunięcie nagrania"),
    ("POST", "/api/videos/{video_id}/marks"): ("mark.set", "Ustawienie znacznika kwarty"),
    ("DELETE", "/api/marks/{mark_id}"): ("mark.delete", "Usunięcie znacznika kwarty"),
    ("POST", "/api/videos/{video_id}/markers"): ("clip.marker", "Dodanie znacznika klipu"),
    ("POST", "/api/videos/{video_id}/markers/undo"): ("clip.marker_undo", "Cofnięcie znacznika klipu"),
    ("DELETE", "/api/clips/{clip_id}"): ("clip.delete", "Usunięcie klipu"),
    ("POST", "/api/videos/{video_id}/clips"): ("clip.range", "Dodanie klipu z zakresu"),
    ("POST", "/api/clips/{clip_id}/range"): ("clip.adjust", "Zmiana granic klipu"),
    ("POST", "/api/videos/{video_id}/quick-clip"): ("clip.quick", "Szybkie dodanie klipu"),
    ("POST", "/videos/{video_id}/notes/commit"): ("clip.notes", "Dodanie klipów z notatek"),
    ("POST", "/api/videos/{video_id}/watch"): ("watch.room", "Utworzenie pokoju wspólnego oglądania"),
    ("POST", "/uploads/"): ("upload.start", "Rozpoczęcie wgrywania nagrania"),
    ("POST", "/uploads/{upload_id}/notes"): ("upload.notes", "Dodanie notatek do wgrywanego nagrania"),
    ("DELETE", "/uploads/{upload_id}"): ("upload.cancel", "Przerwanie wgrywania nagrania"),
    ("POST", "/clips/{clip_id}/adjust"): ("clip.adjust", "Zmiana granic klipu"),
    ("POST", "/clips/{clip_id}/update"): ("clip.update", "Zmiana opisu i tagów klipu"),
    ("POST", "/clips/{clip_id}/recut"): ("clip.recut", "Ponowne wycięcie klipu"),
    ("POST", "/clips/{clip_id}/delete"): ("clip.delete", "Usunięcie klipu"),
    ("POST", "/clips/{clip_id}/rating"): ("rating.save", "Dodanie oceny klipu"),
    ("POST", "/clips/{clip_id}/ratings/{rating_id}/edit"): ("rating.edit", "Zmiana oceny klipu"),
    ("POST", "/clips/{clip_id}/ratings/{rating_id}/delete"): ("rating.delete", "Usunięcie oceny klipu"),
    ("POST", "/clips/{clip_id}/comments"): ("clip_comment.create", "Dodanie komentarza do klipu"),
    ("POST", "/clips/{clip_id}/comments/{comment_id}/edit"): ("clip_comment.edit", "Zmiana komentarza do klipu"),
    ("POST", "/clips/{clip_id}/comments/{comment_id}/delete"): ("clip_comment.delete", "Usunięcie komentarza do klipu"),
    ("POST", "/matches/{match_id}/comments"): ("match_comment.create", "Dodanie komentarza do meczu"),
    ("POST", "/matches/{match_id}/comments/{comment_id}/edit"): ("match_comment.edit", "Zmiana komentarza do meczu"),
    ("POST", "/matches/{match_id}/comments/{comment_id}/delete"): ("match_comment.delete", "Usunięcie komentarza do meczu"),
    ("POST", "/share-links"): ("share.create", "Utworzenie linku do udostępnienia klipów"),
    ("POST", "/share-links/videos/{video_id}"): ("share.create_video", "Utworzenie linku do udostępnienia nagrania"),
    ("POST", "/share-links/{link_id}/revoke"): ("share.revoke", "Unieważnienie linku do udostępnienia"),
    ("POST", "/matches/{match_id}/sheets"): ("sheet.create", "Dodanie arkusza oceny"),
    ("POST", "/sheets/{sheet_id}/edit"): ("sheet.edit", "Zmiana arkusza oceny"),
    ("POST", "/sheets/{sheet_id}/delete"): ("sheet.delete", "Usunięcie arkusza oceny"),
    ("POST", "/self-assessments/new"): ("self_assessment.create_external", "Dodanie samooceny spoza systemu"),
    ("POST", "/matches/{match_id}/self-assessments"): ("self_assessment.create", "Dodanie samooceny meczu"),
    ("POST", "/self-assessments/{self_assessment_id}/edit"): ("self_assessment.edit", "Zmiana samooceny"),
    ("POST", "/self-assessments/{self_assessment_id}/delete"): ("self_assessment.delete", "Usunięcie samooceny"),
    ("POST", "/self-assessments/{self_assessment_id}/reopen"): ("self_assessment.reopen", "Ponowne otwarcie samooceny"),
    ("POST", "/matches/{match_id}/scoresheets"): ("scoresheet.upload", "Dodanie protokołu meczu"),
    ("POST", "/matches/{match_id}/scoresheets/{scoresheet_id}/delete"): ("scoresheet.delete", "Usunięcie protokołu meczu"),
    ("POST", "/notifications/read-all"): ("notification.read_all", "Oznaczenie powiadomień jako przeczytane"),
    ("POST", "/settings/notifications"): ("settings.notifications", "Zmiana ustawień powiadomień e-mail"),
    ("POST", "/settings/notifications/test"): ("settings.notifications_test", "Wysłanie próbnego e-maila"),
    ("POST", "/groups"): ("group.create", "Dodanie grupy"),
    ("POST", "/groups/{group_id}/edit"): ("group.edit", "Zmiana grupy"),
    ("POST", "/groups/{group_id}/referees"): ("group.add_referee", "Dodanie sędziów do grupy"),
    ("POST", "/groups/{group_id}/coaches"): ("group.add_coach", "Dodanie szkoleniowców do grupy"),
    ("POST", "/groups/{group_id}/referees/{user_id}/remove"): ("group.remove_referee", "Usunięcie sędziego z grupy"),
    ("POST", "/groups/{group_id}/coaches/{user_id}/remove"): ("group.remove_coach", "Usunięcie szkoleniowca z grupy"),
    ("POST", "/groups/{group_id}/delete"): ("group.delete", "Usunięcie grupy"),
    ("POST", "/sets"): ("set.create", "Dodanie zestawu klipów"),
    ("POST", "/sets/{set_id}/edit"): ("set.edit", "Zmiana zestawu klipów"),
    ("POST", "/sets/{set_id}/delete"): ("set.delete", "Usunięcie zestawu klipów"),
    ("POST", "/sets/{set_id}/clips/{clip_id}/note"): ("set.clip_note", "Zmiana notatki klipu w zestawie"),
    ("POST", "/sets/{set_id}/clips/{clip_id}/move"): ("set.clip_move", "Zmiana kolejności klipów w zestawie"),
    ("POST", "/sets/{set_id}/clips/{clip_id}/remove"): ("set.clip_remove", "Usunięcie klipu z zestawu"),
    ("POST", "/sets/{set_id}/groups"): ("set.pin_group", "Przypięcie zestawu do grupy"),
    ("POST", "/sets/{set_id}/groups/{group_id}/unpin"): ("set.unpin_group", "Odpięcie zestawu od grupy"),
    ("POST", "/clips/{clip_id}/sets"): ("set.add_clip", "Dodanie klipu do zestawu"),
}

# Downloads worth keeping (GET, logged only when they succeed).
DOWNLOADS: dict[tuple[str, str], tuple[str, str]] = {
    ("GET", "/clips/{clip_id}/download"): ("download.clip", "Pobranie klipu (MP4)"),
    ("GET", "/clips/export.zip"): ("download.clips_zip", "Pobranie klipów (ZIP)"),
    ("GET", "/videos/{video_id}/download"): ("download.video", "Pobranie nagrania"),
    ("GET", "/sets/{set_id}/clips/{clip_id}/download"): ("download.set_clip", "Pobranie klipu z zestawu (MP4)"),
    ("GET", "/s/{code}/clips/{position}/download"): ("download.shared_clip", "Pobranie klipu z linku udostępnionego"),
    ("GET", "/s/{code}/video/download"): ("download.shared_video", "Pobranie nagrania z linku udostępnionego"),
    ("GET", "/s/{code}/zip"): ("download.shared_zip", "Pobranie klipów z linku udostępnionego (ZIP)"),
    ("GET", "/self-assessments/{self_assessment_id}/pdf"): ("download.self_assessment_pdf", "Pobranie samooceny (PDF)"),
    ("GET", "/self-assessments/{self_assessment_id}/zip"): ("download.self_assessment_zip", "Pobranie samooceny (ZIP)"),
    ("GET", "/matches/{match_id}/scoresheets/{scoresheet_id}/download"): ("download.scoresheet", "Pobranie protokołu meczu"),
}

# Not user operations: tus chunks (one per ~50 MB, upload start and finish are logged instead), read-only
# POSTs of the note parser and per-notification reads that fire on every click.
SKIPPED = {
    ("PATCH", "/uploads/{upload_id}"),
    ("POST", "/videos/{video_id}/notes/preview"),
    ("POST", "/api/videos/{video_id}/notes/preview"),
    ("POST", "/api/videos/{video_id}/notes/parse"),
    ("POST", "/api/matches/{match_id}/notes/parse"),
    ("POST", "/notifications/{notification_id}/read"),
    ("POST", "/notifications/{notification_id}/open"),
}

# The same route ends differently depending on the status.
STATUS_LABELS = {
    ("POST", "/uploads/", 507): ("upload.rejected", "Odrzucone wgrywanie — brak miejsca na dysku"),
}

OTHER = "other"
UPLOAD_FINISHED = ("upload.finished", "Zakończenie wgrywania nagrania")

# Only these path parameters become the target, and only when numeric (a share code or a token never is).
TARGET_PARAMS = {
    "workspace_id": "workspace", "match_id": "match", "clip_id": "clip", "video_id": "video", "set_id": "set", "group_id": "group",
    "user_id": "user", "sheet_id": "sheet", "self_assessment_id": "self_assessment",
    "scoresheet_id": "scoresheet", "link_id": "share_link", "category_id": "category",
    "element_id": "sheet_element", "league_id": "league", "tag_id": "tag", "comment_id": "comment", "rating_id": "rating",
    "mark_id": "mark", "rejection_id": "rejection", "invite_id": "invite",
}
TARGET_NAMES = {
    "match": "mecz", "clip": "klip", "video": "nagranie", "set": "zestaw", "group": "grupa",
    "user": "użytkownik", "sheet": "arkusz", "self_assessment": "samoocena", "scoresheet": "protokół",
    "share_link": "link", "category": "kategoria", "sheet_element": "element arkusza", "league": "liga", "tag": "tag",
    "comment": "komentarz", "rating": "ocena", "mark": "znacznik", "rejection": "wpis",
    "workspace": "organizacja", "email": "e-mail", "invite": "zaproszenie",
}
_CREATED = re.compile(r"^/(matches|clips|videos|sets|groups|sheets|self-assessments)/(\d+)(?:[/?#]|$)")
_CREATED_KIND = {"matches": "match", "clips": "clip", "videos": "video", "sets": "set", "groups": "group",
                 "sheets": "sheet", "self-assessments": "self_assessment"}

ACTION_LABELS: dict[str, str] = {}
for _action, _label in (*LABELS.values(), *DOWNLOADS.values(), *STATUS_LABELS.values(), UPLOAD_FINISHED,
                        ("auth.login", "Logowanie"), ("auth.login_failed", "Nieudane logowanie")):
    ACTION_LABELS.setdefault(_action, _label)
ACTION_LABELS[OTHER] = "Inne operacje"


def action_title(action: str) -> str:
    return ACTION_LABELS.get(action, action)


def describe_target(target: str) -> str:
    """"match 12, clip 3" -> "mecz 12, klip 3"."""
    def one(part: str) -> str:
        kind, _, value = part.strip().partition(" ")
        return f"{TARGET_NAMES[kind]} {value}" if kind in TARGET_NAMES else part.strip()
    return ", ".join(one(p) for p in target.split(","))


def annotate(request: Request, **fields: object) -> None:
    """Route-level detail for the middleware: `user_id`, `action`, `label`, `target`."""
    request.scope.setdefault("state", {}).setdefault("audit", {}).update(fields)


def _user_label(user: User | None) -> str:
    return f"{user.name} ({user.email})"[:255] if user else ""


def record(*, user_id: int | None, action: str, label: str, target: str = "", status_code: int = 200,
           ip: str = "") -> None:
    """Own short session; a failure only logs, so it can never break the operation it describes."""
    try:
        with SessionLocal() as db:
            user = db.get(User, user_id) if user_id else None
            db.add(AuditEvent(created_at=utcnow(), user_id=user.id if user else None,
                              user_label=_user_label(user), action=action[:64], label=label[:255],
                              target=redact(target)[:255], status_code=status_code, ip=ip[:64]))
            db.commit()
    except Exception:  # noqa: BLE001
        log.exception("Nie udało się zapisać wpisu dziennika aktywności")


def prune(db: Session) -> int:
    cutoff = utcnow() - timedelta(days=config.AUDIT_KEEP_DAYS)
    removed = db.execute(delete(AuditEvent).where(AuditEvent.created_at < cutoff)).rowcount
    db.commit()
    return removed


def _user_id(user: object) -> int | None:
    try:
        return sa_inspect(user).identity[0]  # still works after a rollback expired the instance
    except Exception:  # noqa: BLE001
        return None


def _target(template: str, params: dict, location: str | None) -> str:
    parts = [f"{TARGET_PARAMS[name]} {params[name]}" for name in re.findall(r"{(\w+)}", template)
             if name in TARGET_PARAMS and str(params.get(name, "")).isdigit()]
    if not parts and location and (found := _CREATED.match(location)):  # e.g. the new match after a redirect
        parts.append(f"{_CREATED_KIND[found.group(1)]} {found.group(2)}")
    return ", ".join(parts)


def build_event(scope: dict, status: int, location: str | None) -> dict | None:
    route = scope.get("route")
    template = getattr(route, "path", None)
    if template is None:  # no such route: scanners would only fill the table
        return None
    method = scope["method"]
    key = (method, template)
    if key in SKIPPED:
        return None
    state = scope.get("state") or {}
    if method == "GET":
        if status >= 400:
            return None
        if key in DOWNLOADS:
            action, label = DOWNLOADS[key]
        else:
            return None
    elif method in MUTATING:
        action, label = STATUS_LABELS.get((*key, status)) or LABELS.get(key) or (OTHER, f"{method} {template}")
    else:
        return None
    extra = state.get("audit", {})
    user_id = extra["user_id"] if "user_id" in extra else _user_id(state["user"]) if state.get("user") else None
    return {
        "user_id": user_id, "action": extra.get("action", action), "label": extra.get("label", label),
        "target": extra.get("target") or _target(template, scope.get("path_params") or {},
                                                 location if status < 400 else None),
        "status_code": status, "ip": auth.client_ip(Request(scope)),
    }


class AuditMiddleware:
    """Outermost, so it sees what the routes and dependencies left in `scope` and the final status."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] not in MUTATING | {"GET"}:
            await self.app(scope, receive, send)
            return
        seen: dict = {}

        async def capture(message):
            if message["type"] == "http.response.start":
                seen["status"] = message["status"]
                seen["location"] = next((v.decode("latin-1") for k, v in message.get("headers", [])
                                         if k.lower() == b"location"), None)
            await send(message)

        try:
            await self.app(scope, receive, capture)
        except Exception:
            seen.setdefault("status", 500)
            raise
        finally:
            if "status" in seen:
                try:
                    event = build_event(scope, seen["status"], seen["location"])
                    if event:
                        await run_in_threadpool(record, **event)
                except Exception:  # noqa: BLE001
                    log.exception("Nie udało się zapisać wpisu dziennika aktywności")
