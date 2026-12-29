import base64
from datetime import date, timedelta
from functools import lru_cache

from app import config, security, uploads
from app.models import (DEFAULT_WORKSPACE_ID, Category, League, Match, MatchOfficial, PeriodMark, SheetElement,
                        UploadSession, User, Video)
from app.storage import storage
from app.timeutil import utcnow

PASSWORD = "correct-horse-battery"
JSON = {"Accept": "application/json"}


@lru_cache(maxsize=1)
def password_hash() -> str:
    """One argon2 hash for the whole test run (hashing is deliberately slow)."""
    return security.hash_password(PASSWORD)


def anon_csrf_headers(client) -> dict:
    """What the Vue app sends before a public POST: the token from `/api/frontend/csrf` (it also sets the cookie)."""
    return {**JSON, "X-CSRF-Token": client.get("/api/frontend/csrf").json()["csrf_token"]}


def api_login(client, email, password=PASSWORD):
    """Log in the way the Vue app does; success is 200 with the session cookie."""
    return client.post("/api/frontend/login", data={"email": email, "password": password},
                       headers=anon_csrf_headers(client))


def give_roles(user: User, roles, workspace_id: int = DEFAULT_WORKSPACE_ID) -> None:
    """The account's whole set of roles as one workspace sees it: global admin plus coach and referee there."""
    user.set_admin("admin" in roles)
    user.set_member_roles(workspace_id, roles)


def join(db, user, *workspace_ids, roles=None) -> None:
    """Makes the account an active member of exactly these workspaces, holding `roles` in each; by default the
    coach and referee roles it holds now.
    """
    if roles is None:
        roles = set().union(*(m.roles for m in user.member_rows))
    user.member_rows = []
    db.flush()
    for workspace_id in workspace_ids:
        user.set_member_roles(workspace_id, roles)
    db.commit()


def make_user(db, roles=("referee",), email="user@example.com", name="Użytkownik", *,
              password=True, active=True) -> User:
    user = User(email=email, name=name, is_active=active,
                password_hash=password_hash() if password else None)
    give_roles(user, roles)
    db.add(user)
    db.commit()
    return user


def make_match(db, officials=(("CC", "Filip Kowalski"), ("U1", "Kasia Żółć")), created_by=None):
    match = Match(date=date(2026, 10, 28), level="II liga", team_a_name="Legia", team_a_color="białe",
                  team_b_name="Wisła", team_b_color="ciemne",
                  created_by=created_by.id if created_by else None)
    for function, who in officials:
        if isinstance(who, User):
            match.officials.append(MatchOfficial(function=function, user_id=who.id))
        else:
            match.officials.append(MatchOfficial(function=function, name=who))
    db.add(match)
    db.commit()
    return match


def make_ready_video(db, match, duration=600.0, content=b"fakevideo"):
    """The "draft" file is plain bytes (no ffmpeg)."""
    video = Video(match_id=match.id, label="Całość", status="ready", duration=duration, fps=25)
    db.add(video)
    db.commit()
    key = f"proxies/{video.id}.mp4"
    with storage.open_write(key) as fh:
        fh.write(content)
    video.proxy_path = key
    db.commit()
    return video


TUS = {"Tus-Resumable": "1.0.0"}


def tus_metadata(**values) -> str:
    return ",".join(f"{k} {base64.b64encode(str(v).encode()).decode()}" for k, v in values.items())


def tus_create(client, match_id, size, filename="mecz.mp4", **meta):
    return client.post("/uploads/", headers={**TUS, "Upload-Length": str(size),
                                             "Upload-Metadata": tus_metadata(filename=filename, match_id=match_id, **meta)})


def tus_patch(client, url, offset, data):
    return client.patch(url, content=data, headers={**TUS, "Upload-Offset": str(offset),
                                                    "Content-Type": "application/offset+octet-stream"})


def tus_upload(client, match_id, data: bytes, filename="mecz.mp4", chunk=None, **meta) -> str:
    r = tus_create(client, match_id, len(data), filename, **meta)
    assert r.status_code == 201, r.text
    url = r.headers["Location"]
    offset = 0
    while offset < len(data):
        part = data[offset:offset + (chunk or len(data))]
        r = tus_patch(client, url, offset, part)
        assert r.status_code == 204, r.text
        offset = int(r.headers["Upload-Offset"])
    return url


def mark_periods(db, video, times=(0.0, 150.0, 300.0, 450.0), periods=("Q1", "Q2", "Q3", "Q4")):
    """Quarter starts of a recording (default Q1-Q4 every 150 s); clips cannot be described without
    them.
    """
    for period, at in zip(periods, times):
        db.add(PeriodMark(video_id=video.id, period=period, time_sec=at))
    db.commit()
    db.refresh(video)
    return video


def category_named(db, name) -> int:
    return db.query(Category.id).filter(Category.name == name).scalar()


SHEET_ELEMENT_NAMES = ["Obowiązki przedmeczowe", "Przygotowanie fizyczne", "Mechanika", "Sygnalizacja", "Ocena kontaktów",
                       "Ocena błędów", "Współpraca", "Kontrola gry", "Przywództwo", "Jakość pracy"]


def seed_sheet_elements(db, names=SHEET_ELEMENT_NAMES):
    """The elements that migration mvp0006 seeds (tests build the schema with create_all, so they are
    added here).
    """
    for index, name in enumerate(names, start=1):
        db.add(SheetElement(name=name, sort=index * 10))
    db.commit()


def make_league(db, name, *, active=True) -> League:
    position = (db.query(League).count() + 1) * 10
    league = League(name=name, position=position, is_active=active)
    db.add(league)
    db.commit()
    return league


def seed_leagues(db, names=("II liga",)):
    """The matches that tests create and submit use "II liga"; migration mvp0014 would have seeded it."""
    for name in names:
        make_league(db, name)


def make_upload(db, user, match, *, size=10_000, offset=0, silent_minutes=0.0, running_minutes=None,
               filename="mecz.mp4", reserved=None, upload_id=None):
    up = UploadSession(
        id=upload_id or f"id{db.query(UploadSession).count()}-{'a' * 20}", user_id=user.id, match_id=match.id,
        filename=filename, size_bytes=size, offset_bytes=offset,
        reserved_bytes=size + config.DRAFT_RESERVE_BYTES if reserved is None else reserved,
        created_at=utcnow() - timedelta(minutes=silent_minutes + (running_minutes or 0)),
        updated_at=utcnow() - timedelta(minutes=silent_minutes))
    db.add(up)
    db.commit()
    storage.open_update(uploads.part_key(up.id)).close()
    return up


def make_standalone_clip(db, author, *, league="II liga", function="CC", referee=None, category="kroki",
                         tag_ids=(), description="", cut=True):
    """A clip without a match as the app leaves it after conversion: the carrier match, a ready video and (with
    `cut`) a clip file, without ffmpeg. `referee` is a User or a typed name; `function="crew"` is the whole crew.
    """
    from app import standalone

    who = referee if referee is not None else author
    details = standalone.Details(
        league=league, function=function, user_id=who.id if isinstance(who, User) else None,
        name=None if isinstance(who, User) else who, category_id=category_named(db, category),
        custom_category=None, description=description, tag_ids=list(tag_ids))

    def video_for(match):
        video = Video(match_id=match.id, status="ready", duration=20.0, fps=25, created_by=author.id)
        db.add(video)
        db.flush()
        return video

    _match, video, clip = standalone.create_clip(db, author, details, video_for)
    db.commit()
    if cut:
        key = f"clips/{clip.id}_v1.mp4"
        with storage.open_write(key) as fh:
            fh.write(b"fakeclip")
        clip.clip_path, clip.clip_version, clip.status = key, 1, "cut"
        db.commit()
    return clip
