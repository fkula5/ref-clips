"""Clips added without a match ("klip bez meczu"): a referee uploads an already trimmed file for training.

Design: such a clip lives in a hidden "carrier" match (`Match.standalone`) that holds the league, at most one
crew slot (the referee in the clip) and the one uploaded video. After conversion the clip spans the whole
file, so ratings, comments, sets, share links, downloads, the referee profile and retention all keep working
unchanged. The carrier never appears as a match: every match list filters with `real_matches()`, and
`get_match` / `get_video` answer 404 for it.
"""
from __future__ import annotations

import os
import shutil
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import datetime

from sqlalchemy import delete as sql_delete, select
from sqlalchemy.orm import Session

from app import config, leagues, services, tags
from app.models import DEFAULT_WORKSPACE_ID, Clip, Job, Match, MatchOfficial, User, Video
from app.storage import storage
from app.textutil import format_clock
from app.timeutil import local_tz, utcnow

CREW = "crew"
FUNCTIONS = {"CC": "CC (pierwszy)", "U1": "U1 (drugi)", "U2": "U2 (trzeci)", CREW: "cała obsada"}
# The clip spans the whole file; the cut clamps this to the real length.
WHOLE_FILE_SECONDS = 3600.0
TITLE = "Klip bez meczu"


class StandaloneError(ValueError):
    status_code = 422


def real_matches():
    """The condition every match list needs: carriers of clips without a match are not matches."""
    return Match.standalone.is_(False)


def size_problem(size: int) -> str | None:
    if size > config.STANDALONE_MAX_BYTES:
        return (f"Plik jest za duży: klip bez meczu może mieć najwyżej {config.STANDALONE_MAX_BYTES // 1024 ** 2} MB. "
                "Przytnij albo zmniejsz plik przed wgraniem.")
    return None


def duration_problem(seconds: float | None) -> str | None:
    if seconds is not None and seconds > config.STANDALONE_MAX_SECONDS + 0.5:
        return (f"Klip jest za długi: trwa {format_clock(seconds)}, a najdłuższy dozwolony to "
                f"{format_clock(config.STANDALONE_MAX_SECONDS)}. Przytnij plik przed wgraniem — aplikacja "
                "nie przycina klipów.")
    return None


@dataclass
class Details:
    """What the add form carries, already checked. Stored in the upload session until the file arrives."""
    league: str
    function: str  # CC / U1 / U2 / CREW
    user_id: int | None
    name: str | None
    category_id: int
    custom_category: str | None
    description: str
    tag_ids: list[int] = field(default_factory=list)

    def to_json(self) -> dict:
        return asdict(self)

    @classmethod
    def from_json(cls, data: Mapping) -> Details:
        return cls(**data)


def check_header(db: Session, fields: Mapping[str, str], workspace_id: int, *, current_league: str = "",
                 assigned: Iterable[int | None] = ()) -> tuple[str, str, int | None, str | None]:
    """League, function and referee (account or typed name)."""
    league = (fields.get("league") or "").strip()
    if not league:
        raise StandaloneError("Wybierz ligę z listy.")
    if league != current_league.strip() and league not in leagues.active_names(db):
        raise StandaloneError("Wybierz ligę z listy.")
    function = (fields.get("function") or "").strip()
    if function not in FUNCTIONS:
        raise StandaloneError("Wskaż, kto gwiżdże: CC, U1, U2 albo cała obsada.")
    if function == CREW:
        return league, function, None, None
    raw_user = (fields.get("referee_user") or "").strip()
    name = " ".join((fields.get("referee_name") or "").split())[:100]
    if raw_user.isdigit():
        if int(raw_user) not in {u.id for u in services.referee_candidates(db, workspace_id, assigned)}:
            raise StandaloneError("Wybrane konto nie jest aktywnym kontem sędziego.")
        return league, function, int(raw_user), None
    if name:
        return league, function, None, name
    raise StandaloneError("Wybierz sędziego z listy kont albo wpisz jego imię i nazwisko.")


def parse_details(db: Session, fields: Mapping[str, str], workspace_id: int, tag_ids=()) -> Details:
    league, function, user_id, name = check_header(db, fields, workspace_id)
    try:
        category, custom, description = services.check_category_and_text(
            db, category_id=fields.get("category_id") or "", custom_category=fields.get("custom_category") or "",
            description=fields.get("description") or "")
    except services.ClipDescribeError as exc:
        raise StandaloneError(str(exc)) from None
    return Details(league, function, user_id, name, category.id, custom, description, tags.parse_ids(tag_ids))


def create_clip(db: Session, author: User, details: Details, video_factory,
                workspace_id: int = DEFAULT_WORKSPACE_ID) -> tuple[Match, Video, Clip]:
    """The carrier match, the video (made by `video_factory(match)`) and the clip with the details. The clip is
    queued for cutting; the cut waits until the conversion is ready.
    """
    match = Match(date=datetime.now(local_tz()).date(), level=details.league, standalone=True,
                  created_by=author.id, workspace_id=workspace_id)
    whole_crew = details.function == CREW
    if not whole_crew:
        match.officials.append(MatchOfficial(function=details.function, user_id=details.user_id, name=details.name))
    db.add(match)
    db.flush()
    video = video_factory(match)
    clip = Clip(
        match_id=match.id, video_id=video.id, author_id=author.id, whole_team=whole_crew,
        official_id=None if whole_crew else match.officials[0].id, category_id=details.category_id,
        custom_category=details.custom_category, description=details.description, time_sec=0.0,
        margin_before=0.0, margin_after=WHOLE_FILE_SECONDS, described_at=utcnow(), described_by_id=author.id,
        status="new", created_at=utcnow())
    db.add(clip)
    db.flush()
    tags.assign(db, clip, details.tag_ids)
    services.queue_cut(db, clip)
    return match, video, clip


def update_clip(db: Session, clip: Clip, user: User, fields: Mapping[str, str], *, edit_header: bool) -> None:
    """The edit form of a clip without a match. League, function and referee change only when `edit_header`
    (staff and the author); everybody who may describe the clip changes category and description.
    """
    match = clip.match
    if edit_header:
        league, function, user_id, name = check_header(db, fields, match.workspace_id, current_league=match.level,
                                                       assigned=[o.user_id for o in match.officials])
    try:
        category, custom, description = services.check_category_and_text(
            db, category_id=fields.get("category_id") or "", custom_category=fields.get("custom_category") or "",
            description=fields.get("description") or "", current_category_id=clip.category_id)
    except services.ClipDescribeError as exc:
        raise StandaloneError(str(exc)) from None
    if edit_header:
        match.level = league
        set_referee(db, clip, function, user_id, name)
    clip.category_id = category.id
    clip.custom_category = custom
    clip.description = description
    if clip.described_at is None:
        clip.described_at = utcnow()
        clip.described_by_id = user.id


def set_referee(db: Session, clip: Clip, function: str, user_id: int | None, name: str | None) -> None:
    """The one crew slot is changed in place, so the clip keeps pointing at it."""
    match = clip.match
    slot = match.officials[0] if match.officials else None
    if function == CREW:
        clip.whole_team, clip.official_id = True, None
        if slot is not None:
            match.officials.remove(slot)
        return
    if slot is None:
        slot = MatchOfficial(function=function, user_id=user_id, name=name)
        match.officials.append(slot)
        db.flush()
    else:
        slot.function, slot.user_id, slot.name = function, user_id, name
    clip.whole_team, clip.official_id = False, slot.id


def form_values(clip: Clip) -> dict:
    """Values of the header fields in the edit form."""
    slot = clip.match.officials[0] if clip.match.officials else None
    return {"league": clip.match.level, "function": slot.function if slot else CREW,
            "referee_user": str(slot.user_id) if slot and slot.user_id else "",
            "referee_name": (slot.name or "") if slot else ""}


def delete_clip(db: Session, clip: Clip) -> None:
    """Removes the carrier with everything in it."""
    match = clip.match
    videos = list(match.videos)
    for video in videos:
        db.execute(sql_delete(Job).where(Job.video_id == video.id))  # the DB would drop them behind the ORM's back
    db.delete(match)
    db.commit()
    for video in videos:
        services.remove_video_files(video)


def filter_clause(source: str):
    """SQL condition on `Clip` for the list's source filter ("match" / "standalone")."""
    carriers = select(Match.id).where(Match.standalone.is_(True))
    return Clip.match_id.in_(carriers) if source == "standalone" else Clip.match_id.not_in(carriers)


def place_clip_file(clip: Clip, video: Video) -> str:
    """The converted file is already the clip, so no second encode: it is linked (or copied) under the clip's
    key and the cut result is stored like any other.
    """
    version = clip.clip_version + 1
    key = f"clips/{clip.id}_v{version}.mp4"
    src, dst = storage.local_path(video.proxy_path), storage.local_path(key)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.stem + ".part.mp4")
    tmp.unlink(missing_ok=True)
    try:
        os.link(src, tmp)
    except OSError:
        shutil.copyfile(src, tmp)
    os.utime(tmp)  # a link keeps the old mtime; the maintenance in the other worker skips only fresh orphans
    tmp.replace(dst)
    return key
