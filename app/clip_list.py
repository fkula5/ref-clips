from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date
from urllib.parse import urlencode

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app import config, feedback, groups, services, standalone, tags, workspaces
from app.models import PERIODS, RATING_VERDICTS, Clip, Match, MatchOfficial, PeriodMark, Rating, Tag, Video
from app.pagination import Page, paginate, parse_page

TEAM = "team"
NO_PERIOD = "none"
DESCRIBED_YES, DESCRIBED_NO = "1", "0"
RATING_ANY, RATING_NONE = "any", "none"
SOURCE_MATCH, SOURCE_STANDALONE = "match", "standalone"
SOURCE_CHOICES = [("", "wszystkie"), (SOURCE_MATCH, "z meczów"), (SOURCE_STANDALONE, "bez meczu")]
TAG_FILTER_MAX = 20
# A verdict means "has at least one such rating".
RATING_CHOICES = [(RATING_ANY, "z oceną (dowolną)"),
                  *((v, f"ma ocenę: {label}") for v, label in RATING_VERDICTS.items()),
                  (RATING_NONE, "bez ocen")]


def _int(raw: str | None) -> int | None:
    raw = (raw or "").strip()
    return int(raw) if raw.isdigit() else None


@dataclass
class ClipFilters:
    match_id: int | None = None
    video_id: int | None = None
    person: str = ""  # "u<account id>", "n<normalised name>" or "team"
    category_id: int | None = None
    period: str = ""
    described: str = ""
    rating: str = ""
    group_id: int | None = None
    since: date | None = None  # match date, from
    tag_ids: tuple[int, ...] = ()  # the clip must have all of them
    source: str = ""  # "match" (from matches), "standalone" (without a match) or all
    page: int = 1

    def pairs(self, *, scope: bool) -> list[tuple[str, str]]:
        pairs = [("person", self.person),
                 ("category_id", str(self.category_id) if self.category_id else ""),
                 ("period", self.period), ("described", self.described), ("rating", self.rating),
                 ("group", str(self.group_id) if self.group_id else ""),
                 ("since", self.since.isoformat() if self.since else ""), ("source", self.source),
                 *(("tag", str(tag_id)) for tag_id in self.tag_ids)]
        if scope:
            pairs = [("match_id", str(self.match_id) if self.match_id else ""),
                     ("video_id", str(self.video_id) if self.video_id else ""), *pairs]
        return [(k, v) for k, v in pairs if v]

    def query(self, *, scope: bool = True, page: int | None = None) -> str:
        """`scope=False` omits match and recording (match-tab and clip-navigation filters only)."""
        pairs = self.pairs(scope=scope)
        if page and page > 1:
            pairs.append(("page", str(page)))
        return urlencode(pairs)

    @property
    def query_without_since(self) -> str:
        return replace(self, since=None, page=1).query()

    def page_query(self, page: int, scope: bool = True) -> str:
        return self.query(scope=scope, page=page)

    @property
    def active(self) -> bool:
        return bool(self.pairs(scope=False))


def _date(raw: str | None) -> date | None:
    try:
        return date.fromisoformat((raw or "").strip())
    except ValueError:
        return None


def _all(params: Mapping[str, str], key: str) -> list[str]:
    return list(params.getlist(key)) if hasattr(params, "getlist") else [v for v in [params.get(key)] if v]


def parse_filters(params: Mapping[str, str]) -> ClipFilters:
    period = (params.get("period") or "").strip()
    described = (params.get("described") or "").strip()
    rating = (params.get("rating") or "").strip()
    source = (params.get("source") or "").strip()
    return ClipFilters(
        match_id=_int(params.get("match_id")), video_id=_int(params.get("video_id")),
        person=(params.get("person") or "").strip()[:200],
        category_id=_int(params.get("category_id")),
        period=period if period in PERIODS or period == NO_PERIOD else "",
        described=described if described in (DESCRIBED_YES, DESCRIBED_NO) else "",
        rating=rating if rating in (RATING_ANY, RATING_NONE, *RATING_VERDICTS) else "",
        group_id=_int(params.get("group")), since=_date(params.get("since")),
        tag_ids=tuple(tags.parse_ids(_all(params, "tag"))[:TAG_FILTER_MAX]),
        source=source if source in (SOURCE_MATCH, SOURCE_STANDALONE) else "",
        page=parse_page(params.get("page")))


def _period_of_clip():
    """SQL twin of `services.period_for`: the latest quarter marker not after the clip."""
    return (select(PeriodMark.period)
            .where(PeriodMark.video_id == Clip.video_id, PeriodMark.time_sec <= Clip.time_sec + 0.001)
            .order_by(PeriodMark.time_sec.desc(), PeriodMark.id.desc()).limit(1).scalar_subquery())


def _filtered(db: Session, *, workspace_id: int | None, rows_of: int | None, match_id=None, video_id=None, person=None,
              category_id=None, period=None, described=None, rating=None, group_id=None, ids=None,
              since: date | None = None, tag_ids=(), source=None):
    """`workspace_id` says whose matches are listed, `rows_of` whose ratings the rating filter looks at (see
    `workspaces.viewing`).
    """
    stmt = select(Clip).where(Clip.match_id.in_(workspaces.match_ids(workspace_id)))
    if source:
        stmt = stmt.where(standalone.filter_clause(source))
    if since:
        stmt = stmt.where(Clip.match_id.in_(select(Match.id).where(Match.date >= since)))
    if match_id:
        stmt = stmt.where(Clip.match_id == match_id)
    if video_id:
        stmt = stmt.where(Clip.video_id == video_id)
    if category_id:
        stmt = stmt.where(Clip.category_id == category_id)
    if group_id:
        stmt = stmt.where(Clip.match_id.in_(groups.match_ids(group_id, workspace_id)))
    if ids:
        stmt = stmt.where(Clip.id.in_(ids))
    if tag_ids:  # ids that no longer exist (a deleted tag in an old link) are ignored, not matched
        for tag_id in db.scalars(select(Tag.id).where(Tag.id.in_(tag_ids))):
            stmt = stmt.where(Clip.tags.any(Tag.id == tag_id))
    if described == DESCRIBED_YES:
        stmt = stmt.where(Clip.described_at.is_not(None))
    elif described == DESCRIBED_NO:
        stmt = stmt.where(Clip.described_at.is_(None))
    rated_here = Rating.workspace_id == rows_of
    if rating == RATING_NONE:
        stmt = stmt.where(~Clip.ratings.any(rated_here))
    elif rating == RATING_ANY:
        stmt = stmt.where(Clip.ratings.any(rated_here))
    elif rating:
        stmt = stmt.where(Clip.ratings.any(rated_here & (Rating.verdict == rating)))
    if period == NO_PERIOD:  # a clip without a match has no quarters: it is not "unknown", it is not applicable
        stmt = stmt.where(_period_of_clip().is_(None), standalone.filter_clause(SOURCE_MATCH))
    elif period:
        stmt = stmt.where(_period_of_clip() == period)
    if person == TEAM:
        stmt = stmt.where(Clip.whole_team.is_(True))
    elif person:
        stmt = stmt.where(Clip.official_id.in_([oid for oid, _, _ in services.person_officials(db, person, workspace_id)]))
    return stmt


def _listing(stmt):
    return (stmt.options(selectinload(Clip.video).selectinload(Video.marks),
                         selectinload(Clip.official).selectinload(MatchOfficial.user), selectinload(Clip.tags))
            .order_by(Clip.match_id.desc(), Clip.video_id, Clip.time_sec, Clip.id))


def query_clips(db: Session, **filters) -> list[Clip]:
    return list(db.scalars(_listing(_filtered(db, **filters))))


def recent_clips(db: Session, limit: int, **filters) -> list[Clip]:
    """Newest markers first (the listing order is by match, which suits a table, not "latest")."""
    stmt = (_filtered(db, **filters)
            .options(selectinload(Clip.video).selectinload(Video.marks),
                     selectinload(Clip.official).selectinload(MatchOfficial.user), selectinload(Clip.match),
                     selectinload(Clip.tags))
            .order_by(Clip.created_at.desc(), Clip.id.desc()).limit(limit))
    return list(db.scalars(stmt))


def _arguments(filters: ClipFilters, workspace_id: int | None, rows_of: int | None, match_id: int | None) -> dict:
    return dict(workspace_id=workspace_id, rows_of=rows_of, match_id=match_id or filters.match_id,
                video_id=filters.video_id,
                person=filters.person or None, category_id=filters.category_id,
                period=filters.period or None, described=filters.described or None,
                rating=filters.rating or None, group_id=filters.group_id, since=filters.since,
                tag_ids=filters.tag_ids, source=filters.source or None)


def select_clips(db: Session, filters: ClipFilters, *, workspace_id: int | None, rows_of: int | None,
                 match_id: int | None = None) -> list[Clip]:
    return query_clips(db, **_arguments(filters, workspace_id, rows_of, match_id))


def select_clip_page(db: Session, filters: ClipFilters, *, workspace_id: int | None, rows_of: int | None,
                     match_id: int | None = None) -> tuple[list[Clip], Page]:
    size = config.CLIP_PAGE_SIZE
    stmt = _filtered(db, **_arguments(filters, workspace_id, rows_of, match_id))
    pager = paginate(db.scalar(select(func.count()).select_from(stmt.subquery())) or 0, filters.page, size)
    clips = list(db.scalars(_listing(stmt).limit(size).offset(pager.offset)))
    return clips, pager


@dataclass
class ClipStats:
    ratings: list[tuple[str, int]]
    comments: int


def clip_stats(db: Session, clips: list[Clip], workspace_id: int | None) -> dict[int, ClipStats]:
    ids = [c.id for c in clips]
    ratings = feedback.rating_counts(db, ids, workspace_id)
    comments = feedback.comment_counts(db, ids, workspace_id)
    return {i: ClipStats(ratings.get(i, []), comments.get(i, 0)) for i in ids}


def match_people(db: Session, match, workspace_id: int | None) -> list[tuple[str, str]]:
    accounts = services.shown_names(db, workspace_id)
    return [(services.person_key(o.user_id, o.name, accounts), o.label) for o in match.officials]
