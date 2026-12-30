"""The managed dictionary of clip tags. Clips reference tags by id, so editing a tag changes it on every clip;
deleting one removes it from the clips (ON DELETE CASCADE).
"""
from __future__ import annotations

import re
from collections.abc import Iterable

from sqlalchemy import delete as sql_delete, func, select
from sqlalchemy.orm import Session

from app import archive
from app.models import Clip, Tag, clip_tags

CODE_MAX, NAME_MAX, DESCRIPTION_MAX = 12, 100, 500
_CODE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]*$")


class TagError(ValueError):
    status_code = 422


class TagInUseError(TagError):
    status_code = 409


class TagExistsError(TagError):
    status_code = 409


def ordered(db: Session) -> list[Tag]:
    return list(db.scalars(select(Tag).order_by(Tag.position, Tag.id)))


def usage_counts(db: Session, *, within=None) -> dict[int, int]:
    """`within` (match ids of one workspace) limits the count to the clips of those matches."""
    query = select(clip_tags.c.tag_id, func.count()).group_by(clip_tags.c.tag_id)
    if within is not None:
        query = query.join(Clip, Clip.id == clip_tags.c.clip_id).where(Clip.match_id.in_(within))
    return {tag_id: n for tag_id, n in db.execute(query)}


def renumber(db: Session) -> list[Tag]:
    items = ordered(db)
    for index, tag in enumerate(items, start=1):
        tag.position = index * 10
    db.flush()
    return items


def _clean(code: str, name: str, description: str) -> tuple[str, str, str]:
    code = (code or "").strip().upper()
    name = " ".join((name or "").split())
    description = (description or "").strip()
    if not code:
        raise TagError("Podaj skrót tagu.")
    if len(code) > CODE_MAX:
        raise TagError(f"Skrót tagu: najwyżej {CODE_MAX} znaków.")
    if not _CODE.match(code):
        raise TagError("Skrót tagu może zawierać tylko litery bez polskich znaków, cyfry i myślnik "
                       "(i nie może zaczynać się od myślnika).")
    if not name:
        raise TagError("Podaj pełną nazwę tagu.")
    if len(name) > NAME_MAX:
        raise TagError(f"Nazwa tagu: najwyżej {NAME_MAX} znaków.")
    if len(description) > DESCRIPTION_MAX:
        raise TagError(f"Opis tagu: najwyżej {DESCRIPTION_MAX} znaków.")
    return code, name, description


def _same_code(db: Session, code: str, own_id: int | None) -> Tag | None:
    return db.scalar(select(Tag).where(func.upper(Tag.code) == code, Tag.id != (own_id or 0)))


def _check_free(db: Session, code: str, own_id: int | None) -> None:
    if other := _same_code(db, code, own_id):
        raise TagExistsError(f"Tag „{other.code}” już istnieje (skróty porównujemy bez względu na wielkość liter).")


def create(db: Session, code: str, name: str, description: str = "") -> Tag:
    code, name, description = _clean(code, name, description)
    _check_free(db, code, None)
    tag = Tag(code=code, name=name, description=description, position=10 ** 6)
    db.add(tag)
    db.flush()
    renumber(db)
    db.commit()
    return tag


def update(db: Session, tag: Tag, code: str, name: str, description: str = "") -> Tag:
    code, name, description = _clean(code, name, description)
    _check_free(db, code, tag.id)
    tag.code, tag.name, tag.description = code, name, description
    db.commit()
    return tag


def delete(db: Session, tag: Tag) -> int:
    """Returns how many clips lost the tag."""
    if usage_counts(db, within=archive.match_ids()).get(tag.id, 0):
        raise TagInUseError(f"Tag {tag.code} jest na klipach zarchiwizowanej organizacji, więc nie można go usunąć.")
    used = usage_counts(db).get(tag.id, 0)
    db.execute(sql_delete(clip_tags).where(clip_tags.c.tag_id == tag.id))
    db.delete(tag)
    db.flush()
    renumber(db)
    db.commit()
    return used


def move(db: Session, tag: Tag, direction: str) -> None:
    if direction not in ("up", "down"):
        raise TagError("Nieznany kierunek przesunięcia.")
    items = renumber(db)
    index = items.index(tag)
    other = index - 1 if direction == "up" else index + 1
    if 0 <= other < len(items):
        tag.position, items[other].position = items[other].position, tag.position
    db.commit()


def parse_ids(raw: Iterable[str | int]) -> list[int]:
    """Ids from form or query values; anything that is not a number is dropped, repeats are collapsed."""
    found: dict[int, None] = {}
    for value in raw:
        text = str(value).strip()
        if text.isdigit():
            found[int(text)] = None
    return list(found)


def assign(db: Session, clip: Clip, raw_ids: Iterable[str | int]) -> None:
    """Replaces the clip's tags with the chosen ones. Ids outside the dictionary (a tag deleted while the form
    was open) are ignored, so only dictionary tags can ever be attached.
    """
    ids = parse_ids(raw_ids)
    chosen = list(db.scalars(select(Tag).where(Tag.id.in_(ids)))) if ids else []
    clip.tags = sorted(chosen, key=lambda t: (t.position, t.id))


def filename_part(clip: Clip) -> str:
    """Codes in dictionary order joined by hyphens ("DW-HD"); the code alphabet is already file-name safe."""
    return "-".join(tag.code for tag in clip.tags)

