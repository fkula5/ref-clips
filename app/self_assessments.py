"""Referee self-assessment ("Arkusz samooceny"). The header is read from the match, or typed by the author
on a standalone sheet (a match that is not in the system, `match_id` NULL). A clip row keeps text snapshots
of the clip's time and name, taken when the clip is added and refreshed on every save of a draft, so a
submitted sheet stays readable if the clip is later deleted; the time only identifies the clip in the form,
the report leaves its column empty. A manual row has no clip and its name is the author's own text, never
refreshed. Posted fields that are missing are left untouched, so a
stale form can never wipe stored text.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app import archive, config, notify, permissions, services, share, tags, workspaces
from app.models import Clip, Match, SelfAssessment, SelfAssessmentClip, User, Workspace
from app.pagination import Page, paginate
from app.textutil import format_clock, slugify
from app.timeutil import utcnow

NO_FORM_MESSAGE = ("W tej organizacji arkusz samooceny jest wyłączony: samooceny można tylko przeglądać i pobierać, "
                   "nie można ich tworzyć ani zmieniać.")
MIN_CLIPS = 3
LABEL_MAX = 200
# The wording is the Excel sheet's, including "opinię" in the first question.
QUESTIONS = (
    ("opinion", "Co uważam o swoim sędziowaniu? (ogólne opinię o swoim sędziowaniu)"),
    ("good", "Co było dobre w tym meczu i co chciałbym zachować na kolejne mecze?"),
    ("bad", "Co było złe w tym meczu i co chciałbym zmienić w kolejnych meczach?"),
)
ASSISTANTS = ("U1", "U2")
# Typed header of a standalone sheet: (field, label, required)
HEADER_FIELDS = (
    ("league", "Liga", True), ("home_team", "Gospodarze", True), ("away_team", "Goście", True),
    ("main_referee", "Sędzia główny", True), ("assistant_referees", "Sędzia pomocniczy", False),
)


class SelfAssessmentError(Exception):
    status_code = 422

    def __init__(self, *errors: str, saved: bool = False):
        super().__init__(" ".join(errors))
        self.errors = list(errors)
        self.saved = saved  # the draft content was stored although the action failed


@dataclass(frozen=True)
class Header:
    level: str
    date: str
    team_a: str
    team_b: str
    main_referee: str
    assistants: str


def header(sa: SelfAssessment) -> Header:
    match = sa.match
    if match is None:
        return Header(
            level=sa.league, date=sa.match_date.strftime("%d.%m.%Y") if sa.match_date else "",
            team_a=sa.home_team, team_b=sa.away_team, main_referee=sa.main_referee,
            assistants=sa.assistant_referees)

    def name(function: str) -> str:
        official = match.official(function)
        return official.display_name if official else ""

    return Header(
        level=match.level, date=match.date.strftime("%d.%m.%Y"),
        team_a=match.team_a_name or match.team_a_color, team_b=match.team_b_name or match.team_b_color,
        main_referee=name("CC"), assistants=", ".join(n for n in map(name, ASSISTANTS) if n))


def has_form(db: Session, workspace_id: int | None) -> bool:
    return bool(db.scalar(select(Workspace.self_assessment_form).where(Workspace.id == workspace_id)))


def writable(db: Session, sa: SelfAssessment) -> bool:
    """Without the form in its workspace a sheet can still be read and downloaded, but not changed."""
    return archive.writable(db, sa) and has_form(db, sa.workspace_id)


def offered(db: Session, user: User, workspace_id: int | None) -> bool:
    """Whether the menu leads to the list: there is a form to fill in, or sheets there that the user may see."""
    if not permissions.can_see_self_assessments(user, workspace_id):
        return False
    if has_form(db, workspace_id):
        return True
    seen = SelfAssessment.user_id == user.id
    if permissions.can_view_submitted_self_assessments(user, workspace_id):
        seen = or_(seen, SelfAssessment.status == "submitted")
    return db.scalar(select(SelfAssessment.id).where(seen, workspaces.self_assessments_in(workspace_id))
                     .limit(1)) is not None


def clip_labels(clip: Clip) -> tuple[str, str]:
    """(time, name) as the app labels the clip: the recording and the time in it, plus the quarter and the
    time since its start when marks exist; the category (the custom one when it has a name).
    """
    time = f"{clip.video.display_name}, {format_clock(clip.time_sec)}"
    position = services.period_position(clip.video.marks, clip.time_sec)
    if position:
        time += f" ({position[0]} · {format_clock(position[1])})"
    return time[:LABEL_MAX], (clip.category_label or "bez kategorii")[:LABEL_MAX]


def match_clips(db: Session, match: Match) -> list[Clip]:
    return list(db.scalars(
        select(Clip).where(Clip.match_id == match.id).order_by(Clip.video_id, Clip.time_sec, Clip.id)
        .options(selectinload(Clip.category))))


def available_clips(db: Session, sa: SelfAssessment) -> list[tuple[Clip, str, str]]:
    """The match's clips not yet on the sheet, with their labels; none for a standalone sheet."""
    if sa.match is None:
        return []
    used = {row.clip_id for row in sa.rows}
    return [(clip, *clip_labels(clip)) for clip in match_clips(db, sa.match) if clip.id not in used]


def visible_to(user: User, match: Match, workspace_id: int | None) -> list[SelfAssessment]:
    found = [s for s in match.self_assessments
             if s.workspace_id == workspace_id and permissions.can_view_self_assessment(user, s)]
    return sorted(found, key=lambda s: (s.user_id != user.id, s.submitted_at or s.created_at, s.id))


def own_in(match: Match, user: User, workspace_id: int | None) -> SelfAssessment | None:
    return next((s for s in match.self_assessments
                 if s.user_id == user.id and s.workspace_id == workspace_id), None)


def get_or_create(db: Session, match: Match, user: User, workspace_id: int) -> tuple[SelfAssessment, bool]:
    """The unique constraint (match, user, workspace) decides a race of two requests: the loser gets the winner's
    sheet.
    """
    own = select(SelfAssessment).where(SelfAssessment.match_id == match.id, SelfAssessment.user_id == user.id,
                                       SelfAssessment.workspace_id == workspace_id)
    existing = db.scalar(own)
    if existing is not None:
        return existing, False
    now = utcnow()
    sa = SelfAssessment(match_id=match.id, user_id=user.id, workspace_id=workspace_id,
                        created_at=now, updated_at=now)
    db.add(sa)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        return db.scalars(own).one(), False
    return sa, True


def create_standalone(db: Session, user: User, workspace_id: int) -> SelfAssessment:
    now = utcnow()
    sa = SelfAssessment(match_id=None, user_id=user.id, workspace_id=workspace_id, created_at=now, updated_at=now)
    db.add(sa)
    db.flush()
    return sa


def desc_key(row: SelfAssessmentClip) -> str:
    return f"desc_{row.id}"


def name_key(row: SelfAssessmentClip) -> str:
    return f"name_{row.id}"


def form_values(sa: SelfAssessment) -> dict[str, str]:
    values = {key: getattr(sa, key) for key, _ in QUESTIONS}
    values.update({desc_key(row): row.description for row in sa.rows})
    for row in sa.rows:
        if row.is_manual:
            values[name_key(row)] = row.name_label
    if sa.is_standalone:
        values.update({key: getattr(sa, key) for key, _, _ in HEADER_FIELDS})
        values["match_date"] = sa.match_date.isoformat() if sa.match_date else ""
    return values


def ordered(sa: SelfAssessment, order: list[int] | None) -> list[SelfAssessmentClip]:
    """Rows in the order the user's form showed them; rows the form did not know keep their place after."""
    if not order:
        return list(sa.rows)
    rank = {row_id: i for i, row_id in enumerate(order)}
    return sorted(sa.rows, key=lambda r: (rank.get(r.id, len(rank) + r.position), r.id))


def _text(raw: str | None, label: str, errors: list[str]) -> str | None:
    if raw is None:
        return None
    text = raw.replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(text) > config.TEXT_MAX_CHARS:
        errors.append(f"{label}: najwyżej {config.TEXT_MAX_CHARS} znaków (jest {len(text)}).")
    return text


def _line(raw: str | None, label: str, errors: list[str]) -> str | None:
    """A one-line field (header, time, name): line breaks become spaces."""
    if raw is None:
        return None
    text = " ".join(raw.split())
    if len(text) > LABEL_MAX:
        errors.append(f"{label}: najwyżej {LABEL_MAX} znaków (jest {len(text)}).")
    return text


def _renumber(sa: SelfAssessment, rows: list[SelfAssessmentClip]) -> None:
    for position, row in enumerate(rows):
        row.position = position
    sa.rows[:] = rows


def _apply(sa: SelfAssessment, fields: dict[str, str], order: list[int]) -> None:
    """Raises SelfAssessmentError listing every problem (nothing is changed)."""
    errors: list[str] = []
    clean: dict[str, str] = {}
    for number, (key, _) in enumerate(QUESTIONS, start=1):
        value = _text(fields.get(key), f"Pytanie {number}", errors)
        if value is not None:
            clean[key] = value
    for position, row in enumerate(ordered(sa, order), start=1):
        value = _text(fields.get(desc_key(row)), f"Klip {position}, opis", errors)
        if value is not None:
            clean[desc_key(row)] = value
        if row.is_manual:
            value = _line(fields.get(name_key(row)), f"Klip {position}, nazwa klipu", errors)
            if value is not None:
                clean[name_key(row)] = value
    match_date = sa.match_date
    if sa.is_standalone:
        for key, label, _ in HEADER_FIELDS:
            value = _line(fields.get(key), label, errors)
            if value is not None:
                clean[key] = value
        raw_date = fields.get("match_date")
        if raw_date is not None:
            try:
                match_date = date.fromisoformat(raw_date.strip()) if raw_date.strip() else None
            except ValueError:
                errors.append("Data meczu: wpisz poprawną datę.")
    if errors:
        raise SelfAssessmentError(*errors)
    changed = False
    if sa.is_standalone:
        for key, _, _ in HEADER_FIELDS:
            if key in clean and getattr(sa, key) != clean[key]:
                setattr(sa, key, clean[key])
                changed = True
        if match_date != sa.match_date:
            sa.match_date = match_date
            changed = True
    for key, _ in QUESTIONS:
        if key in clean and getattr(sa, key) != clean[key]:
            setattr(sa, key, clean[key])
            changed = True
    rows = ordered(sa, order)
    for row in rows:
        if desc_key(row) in clean and row.description != clean[desc_key(row)]:
            row.description = clean[desc_key(row)]
            changed = True
        if row.is_manual:
            if name_key(row) in clean and row.name_label != clean[name_key(row)]:
                row.name_label = clean[name_key(row)]
                changed = True
        elif row.clip is not None:
            row.time_label, row.name_label = clip_labels(row.clip)
    if [r.id for r in rows] != [r.id for r in sa.rows]:
        changed = True
    _renumber(sa, rows)
    if changed:
        sa.updated_at = utcnow()


def _add(db: Session, sa: SelfAssessment, clip_id: int) -> None:
    clip = db.get(Clip, clip_id)
    if sa.match_id is None or clip is None or clip.match_id != sa.match_id:
        raise SelfAssessmentError("Tego klipu nie ma w tym meczu.")
    if any(row.clip_id == clip.id for row in sa.rows):
        raise SelfAssessmentError("Ten klip jest już w samoocenie.")
    time, name = clip_labels(clip)
    # Copied once, now: later changes of the clip's description never reach the sheet.
    sa.rows.append(SelfAssessmentClip(clip_id=clip.id, position=len(sa.rows), description=clip.description or "",
                                      time_label=time, name_label=name))
    sa.updated_at = utcnow()
    try:
        db.flush()
    except IntegrityError:
        raise SelfAssessmentError("Ten klip jest już w samoocenie.") from None


def _add_manual(sa: SelfAssessment) -> None:
    sa.rows.append(SelfAssessmentClip(clip_id=None, is_manual=True, position=len(sa.rows)))
    sa.updated_at = utcnow()


def _row(sa: SelfAssessment, row_id: str) -> SelfAssessmentClip | None:
    return next((r for r in sa.rows if str(r.id) == row_id), None)


def _remove(sa: SelfAssessment, row_id: str) -> None:
    row = _row(sa, row_id)
    if row is not None:
        sa.rows.remove(row)
        _renumber(sa, list(sa.rows))
        sa.updated_at = utcnow()


def _move(sa: SelfAssessment, row_id: str, step: int) -> None:
    row = _row(sa, row_id)
    rows = list(sa.rows)
    if row is None:
        return
    index = rows.index(row)
    target = index + step
    if 0 <= target < len(rows):
        rows[index], rows[target] = rows[target], rows[index]
        _renumber(sa, rows)
        sa.updated_at = utcnow()


def problems(sa: SelfAssessment) -> list[str]:
    """What stops the sheet from being submitted."""
    found = []
    if sa.is_standalone:
        for key, label, required in HEADER_FIELDS:
            if required and not getattr(sa, key).strip():
                found.append(f"{label}: wpisz wartość.")
        if sa.match_date is None:
            found.append("Data meczu: wybierz datę.")
    if len(sa.rows) < MIN_CLIPS:
        found.append(f"Dodaj co najmniej {MIN_CLIPS} klipy — teraz jest ich {len(sa.rows)}.")
    for number, row in enumerate(sa.rows, start=1):
        if row.is_manual:
            for text, label in ((row.name_label, "nazwę klipu"), (row.description, "opis")):
                if not text.strip():
                    found.append(f"Klip {number}: wpisz {label}.")
        elif not row.description.strip():
            found.append(f"Klip {number} ({row.name_label}): wpisz opis.")
    for number, (key, _) in enumerate(QUESTIONS, start=1):
        if not getattr(sa, key).strip():
            found.append(f"Pytanie {number}: wpisz odpowiedź.")
    return found


def save(db: Session, sa: SelfAssessment, fields: dict[str, str], order: list[int], action: str = "save") -> bool:
    """`action` is save, submit, add:<clip id>, manual (a new manual row), remove:<row id>, up:<row id> or
    down:<row id>. A row action
    stores the typed text first, so nothing typed is lost. Returns whether the sheet was submitted.
    """
    _apply(sa, fields, order)
    verb, _, target = action.partition(":")
    if verb == "add":
        try:
            _add(db, sa, int(target))
        except ValueError:
            raise SelfAssessmentError("Tego klipu nie ma w tym meczu.") from None
    elif verb == "manual":
        _add_manual(sa)
    elif verb == "remove":
        _remove(sa, target)
    elif verb in ("up", "down"):
        _move(sa, target, -1 if verb == "up" else 1)
    elif verb == "submit":
        found = problems(sa)
        if found:
            raise SelfAssessmentError(*found, saved=True)
        now = utcnow()
        sa.status, sa.submitted_at, sa.updated_at = "submitted", now, now
        db.flush()
        notify.self_assessment_submitted(db, sa)
        return True
    db.flush()
    return False


def reopen(sa: SelfAssessment) -> None:
    """`submitted_at` stays, so it keeps showing when the sheet was first sent."""
    sa.status = "draft"
    sa.updated_at = utcnow()


def clip_hint(sa: SelfAssessment) -> dict[int, str]:
    """Row id -> the clip's current description, for the "insert the clip's description" button."""
    return {row.id: row.clip.description for row in sa.rows if row.clip is not None and row.clip.description}


def listing(db: Session, user: User, requested: int,
            workspace_id: int | None) -> tuple[list[SelfAssessment], Page, list[SelfAssessment]]:
    """(submitted sheets the user may see, their pager, the user's own sheets with drafts)."""
    load = (selectinload(SelfAssessment.match), selectinload(SelfAssessment.author))
    here = workspaces.self_assessments_in(workspace_id)
    mine = list(db.scalars(select(SelfAssessment).where(SelfAssessment.user_id == user.id, here).options(*load)
                           .order_by(SelfAssessment.updated_at.desc(), SelfAssessment.id.desc())))
    submitted: list[SelfAssessment] = []
    pager = paginate(0, 1, config.SELF_ASSESSMENT_PAGE_SIZE)
    if permissions.can_view_submitted_self_assessments(user, workspace_id):
        total = db.scalar(select(func.count()).select_from(SelfAssessment)
                          .where(SelfAssessment.status == "submitted", here)) or 0
        pager = paginate(total, requested, config.SELF_ASSESSMENT_PAGE_SIZE)
        submitted = list(db.scalars(
            select(SelfAssessment).where(SelfAssessment.status == "submitted", here).options(*load)
            .order_by(SelfAssessment.submitted_at.desc(), SelfAssessment.id.desc())
            .limit(pager.size).offset(pager.offset)))
    return submitted, pager, mine


def pdf_filename(sa: SelfAssessment) -> str:
    """samoocena_date_teams_function.pdf, e.g. samoocena_2026-10-28_Legia-Wisla_CC.pdf (ASCII only). The
    function, not the name, like the recording downloads; a referee no longer in the crew gets none, and a
    standalone sheet never has one.
    """
    match = sa.match
    names = (match.team_a_name, match.team_b_name) if match else (sa.home_team, sa.away_team)
    teams = "-".join(part for part in (slugify(name)[:40].strip("-") for name in names) if part)
    day = match.date if match else sa.match_date
    # A standalone sheet has no crew slot, so no function.
    function = next((o.function for o in match.officials if o.user_id == sa.user_id), "") if match else ""
    return "_".join(part for part in ("samoocena", day.isoformat() if day else "", teams, function) if part) + ".pdf"


def zip_filename(sa: SelfAssessment) -> str:
    return pdf_filename(sa).removesuffix(".pdf") + ".zip"


def build_zip(sa: SelfAssessment, pdf: bytes) -> Path:
    """The PDF and `klipy/NN_<name>.mp4`, NN being the row number in the PDF, so a skipped row leaves a gap
    instead of renumbering the rest. Rows without a file are listed in README.txt.
    """
    members: list[share.Member] = [(pdf_filename(sa), pdf)]
    skipped: list[str] = []
    for number, row in enumerate(sa.rows, start=1):
        if row.is_manual:
            reason = "wiersz wpisany ręcznie"
        elif row.clip is None:
            reason = "klip usunięty z platformy"
        elif not share.has_file(row.clip):
            reason = "klip jeszcze nie został wycięty (albo jego plik jest niedostępny)"
        else:
            slug = slugify(row.name_label)[:services.FILENAME_PART_MAX].strip("-") or "klip"
            codes = slugify(tags.filename_part(row.clip))
            members.append((f"klipy/{number:02d}_{slug}{'_' + codes if codes else ''}.mp4", row.clip.clip_path))
            continue
        skipped.append(f"{number}. {row.name_label} — {reason}")
    if skipped:
        readme = "Tych wierszy samooceny nie ma w folderze klipy:\n\n" + "\n".join(skipped) + "\n"
        members.append(("README.txt", readme.encode()))
    return share.write_zip(members, "samoocena-")
