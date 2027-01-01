import pytest
from sqlalchemy import event, select
from sqlalchemy.exc import IntegrityError

from app import clip_list, config, feedback
from app.db import engine
from app.models import DEFAULT_WORKSPACE_ID, Clip, Comment, Match, Rating, User
from tests.conftest import login_client
from tests.helpers import make_match, make_ready_video, make_user

JSON = {"Accept": "application/json"}


@pytest.fixture()
def world(db, make_client):
    people = {}
    for key, roles in dict(admin=("admin",), coach=("coach",), coach2=("coach",), referee=("referee",),
                           admin_coach=("admin", "coach"), referee_coach=("referee", "coach"),
                           norole=()).items():
        people[key] = make_client(*roles, name=f"Osoba {key}", email=f"{key}@example.com")
    member_client, member = make_client("referee", name="Sędzia z obsady")
    match = make_match(db, officials=(("CC", member), ("U1", "Wpisany Sędzia")), created_by=people["coach"][1])
    video = make_ready_video(db, match)
    other_match = make_match(db, officials=(("CC", "Ktoś Inny"), ("U1", "Ktoś Jeszcze")))
    other_video = make_ready_video(db, other_match)

    def clip(video_, time_sec):
        c = Clip(match_id=video_.match_id, video_id=video_.id, author_id=people["coach"][1].id, time_sec=time_sec)
        db.add(c)
        db.commit()
        return c

    return dict(people=people, member=(member_client, member), match=match, other_match=other_match,
                clip=clip(video, 100), clip2=clip(video, 200), other_clip=clip(other_video, 50),
                clients={k: v[0] for k, v in people.items()}, users={k: v[1] for k, v in people.items()})


def rate(client, clip, verdict="correct", comment="", **kw):
    return client.post(f"/clips/{clip.id}/rating", data={"verdict": verdict, "comment": comment},
                       headers=JSON, **kw)


def clip_json(client, clip):
    r = client.get(f"/api/frontend/clips/{clip.id}")
    assert r.status_code == 200, r.text
    return r.json()


def add_rating(db, clip, coach, verdict="correct", comment=""):
    rating = Rating(clip_id=clip.id, coach_id=coach.id, verdict=verdict, comment=comment,
                    workspace_id=DEFAULT_WORKSPACE_ID)
    db.add(rating)
    db.commit()
    return rating


def add_comment(db, author, body="Komentarz", *, clip=None, match=None):
    comment = Comment(clip_id=clip.id if clip else None, match_id=match.id if match else None,
                      author_id=author.id, body=body, workspace_id=DEFAULT_WORKSPACE_ID)
    db.add(comment)
    db.commit()
    return comment


@pytest.mark.parametrize("who,allowed", [
    ("admin", False),
    ("coach", True),
    ("referee", False),
    ("admin_coach", True),
    ("referee_coach", True),
    ("norole", False),
])
def test_rating_permission_per_role(world, db, who, allowed):
    r = rate(world["clients"][who], world["clip"], "incorrect", "Nie było kontaktu")
    assert r.status_code == (204 if allowed else 403), who
    rows = db.scalars(select(Rating)).all()
    if allowed:
        assert len(rows) == 1 and rows[0].coach_id == world["users"][who].id and rows[0].verdict == "incorrect"
    else:
        assert rows == []


def test_rating_requires_login_and_csrf(world, db, anon_client):
    url = f"/clips/{world['clip'].id}/rating"
    assert anon_client.post(url, data={"verdict": "correct"}, headers=JSON).status_code == 401
    client = world["clients"]["coach"]
    client.headers.pop("X-CSRF-Token")
    assert client.post(url, data={"verdict": "correct"}, headers=JSON).status_code == 403
    client.headers["X-CSRF-Token"] = "zly-token"
    assert client.post(url, data={"verdict": "correct"}, headers=JSON).status_code == 403
    assert db.scalar(select(Rating)) is None


def test_rating_for_missing_clip_is_404(world):
    assert rate(world["clients"]["coach"], type("C", (), {"id": 99999})).status_code == 404


def test_rating_is_upsert_one_per_coach_and_clip(world, db):
    coach, clip = world["clients"]["coach"], world["clip"]
    assert rate(coach, clip, "correct", "Pierwsza").status_code == 204
    rating = db.scalar(select(Rating))
    assert rating.updated_at == rating.created_at and not feedback.is_edited(rating)
    assert rate(coach, clip, "debatable", "Po namyśle").status_code == 204
    db.expire_all()
    rows = db.scalars(select(Rating)).all()
    assert len(rows) == 1 and rows[0].verdict == "debatable" and rows[0].comment == "Po namyśle"
    assert feedback.is_edited(rows[0])
    assert rate(world["clients"]["coach2"], clip, "incorrect").status_code == 204
    assert rate(coach, world["clip2"], "correct").status_code == 204
    assert db.query(Rating).count() == 3


def test_resubmitting_the_same_rating_does_not_mark_it_changed(world, db):
    coach, clip = world["clients"]["coach"], world["clip"]
    rate(coach, clip, "correct", "Tak")
    before = db.scalar(select(Rating)).updated_at
    rate(coach, clip, "correct", "Tak")
    db.expire_all()
    assert db.scalar(select(Rating)).updated_at == before


def test_rating_race_on_unique_pair_updates_instead_of_failing(world, db, monkeypatch):
    """Two parallel requests: the second does not see the first's rating on SELECT, but uniqueness stops
    it.
    """
    clip, coach = world["clip"], world["users"]["coach"]
    add_rating(db, clip, coach, "correct", "Z pierwszego żądania")
    real = feedback._own_rating
    calls = []

    def stale(db_, clip_id, coach_id):
        calls.append(1)
        return None if len(calls) == 1 else real(db_, clip_id, coach_id)

    monkeypatch.setattr(feedback, "_own_rating", stale)
    r = rate(world["clients"]["coach"], clip, "incorrect", "Z drugiego żądania")
    assert r.status_code == 204 and len(calls) == 2
    db.expire_all()
    rows = db.scalars(select(Rating)).all()
    assert len(rows) == 1 and rows[0].verdict == "incorrect" and rows[0].comment == "Z drugiego żądania"


def test_rating_edit_and_delete_rules(world, db):
    clip, c = world["clip"], world["clients"]
    rating = add_rating(db, clip, world["users"]["coach"], "correct", "Moja")
    edit = f"/clips/{clip.id}/ratings/{rating.id}/edit"
    delete = f"/clips/{clip.id}/ratings/{rating.id}/delete"
    data = {"verdict": "incorrect", "comment": "Zmiana"}
    for who in ("coach2", "referee", "referee_coach", "norole"):
        assert c[who].post(edit, data=data, headers=JSON).status_code == 403, who
        assert c[who].post(delete, headers=JSON).status_code == 403, who
    db.expire_all()
    assert db.get(Rating, rating.id).verdict == "correct"
    assert c["coach"].post(edit, data=data, headers=JSON).status_code == 204
    db.expire_all()
    assert db.get(Rating, rating.id).verdict == "incorrect"
    assert c["admin"].post(edit, data={"verdict": "debatable", "comment": "Admin"}, headers=JSON).status_code == 204
    db.expire_all()
    changed = db.get(Rating, rating.id)
    assert changed.verdict == "debatable" and changed.comment == "Admin"
    assert changed.coach_id == world["users"]["coach"].id and feedback.is_edited(changed)
    assert c["admin_coach"].post(edit, data=data, headers=JSON).status_code == 204
    db.expire_all()
    assert db.get(Rating, rating.id).coach_id == world["users"]["coach"].id
    assert c["coach"].post(delete, headers=JSON).status_code == 204
    assert db.scalar(select(Rating)) is None


def test_admin_deletes_someone_elses_rating(world, db):
    rating = add_rating(db, world["clip"], world["users"]["coach"])
    r = world["clients"]["admin"].post(f"/clips/{world['clip'].id}/ratings/{rating.id}/delete", headers=JSON)
    assert r.status_code == 204 and db.scalar(select(Rating)) is None


def test_rating_must_belong_to_clip_from_url(world, db):
    rating = add_rating(db, world["clip"], world["users"]["coach"])
    wrong = world["clip2"]
    for who in ("coach", "admin"):
        client = world["clients"][who]
        assert client.post(f"/clips/{wrong.id}/ratings/{rating.id}/edit",
                           data={"verdict": "incorrect"}, headers=JSON).status_code == 404
        assert client.post(f"/clips/{wrong.id}/ratings/{rating.id}/delete", headers=JSON).status_code == 404
    assert client.post(f"/clips/{world['clip'].id}/ratings/99999/delete", headers=JSON).status_code == 404
    db.expire_all()
    assert db.get(Rating, rating.id).verdict == "correct"


def test_rating_write_routes_need_login_and_csrf(world, db, anon_client):
    rating = add_rating(db, world["clip"], world["users"]["coach"])
    base = f"/clips/{world['clip'].id}/ratings/{rating.id}"
    for suffix in ("/edit", "/delete"):
        assert anon_client.post(base + suffix, data={"verdict": "correct"}, headers=JSON).status_code == 401
        client = world["clients"]["admin"]
        token = client.headers.pop("X-CSRF-Token")
        assert client.post(base + suffix, data={"verdict": "correct"}, headers=JSON).status_code == 403
        client.headers["X-CSRF-Token"] = token
    assert db.get(Rating, rating.id) is not None


def test_rating_validation_errors(world, db):
    coach, clip = world["clients"]["coach"], world["clip"]
    r = rate(coach, clip, "swietna", "Mój komentarz")
    assert r.status_code == 422 and "Ocena: wybierz" in r.json()["detail"]
    r = rate(coach, clip, "")
    assert r.status_code == 422
    r = rate(coach, clip, "correct", "x" * 5001)
    assert r.status_code == 422 and "najwyżej 5000 znaków" in r.json()["detail"]
    assert db.scalar(select(Rating)) is None
    assert rate(coach, clip, "correct", "x" * 5000).status_code == 204


def test_rating_comment_is_optional_and_trimmed(world, db):
    rate(world["clients"]["coach"], world["clip"], "correct", "  \n ")
    assert db.scalar(select(Rating)).comment == ""


def test_clip_detail_lists_all_ratings_with_author_and_change_info(world, db):
    clip = world["clip"]
    rate(world["clients"]["coach"], clip, "correct", "Zgadzam się <b>z</b> decyzją")
    rate(world["clients"]["coach2"], clip, "incorrect")
    rate(world["clients"]["coach"], clip, "debatable", "Jednak dyskusyjna")
    ratings = clip_json(world["clients"]["referee"], clip)["ratings"]
    assert [(r["author"], r["verdict"], r["text"]) for r in ratings] == [
        ("Osoba coach", "dyskusyjna", "Jednak dyskusyjna"), ("Osoba coach2", "nieprawidłowa", "")]
    assert not any(r["mine"] or r["can_edit"] or r["can_delete"] for r in ratings)
    db.expire_all()
    edited = {r.coach_id: feedback.is_edited(r) for r in db.scalars(select(Rating))}
    assert edited == {world["users"]["coach"].id: True, world["users"]["coach2"].id: False}


def test_rating_form_only_for_coaches_and_prefilled(world, db):
    clip, c = world["clip"], world["clients"]
    for who in ("admin", "referee", "norole"):
        assert clip_json(c[who], clip)["can_rate"] is False, who
    for who in ("coach", "admin_coach", "referee_coach"):
        assert clip_json(c[who], clip)["can_rate"] is True, who
    rate(c["coach"], clip, "debatable", "Wstępnie")
    mine = [r for r in clip_json(c["coach"], clip)["ratings"] if r["mine"]]
    assert [(r["verdict_key"], r["text"]) for r in mine] == [("debatable", "Wstępnie")]


def test_admin_sees_change_and_delete_on_foreign_ratings(world, db):
    add_rating(db, world["clip"], world["users"]["coach"], "correct", "Ocena trenera")

    def flags(who):
        (rating,) = clip_json(world["clients"][who], world["clip"])["ratings"]
        return rating["can_edit"], rating["can_delete"]

    assert flags("admin") == (True, True)
    assert flags("coach2") == (False, False)
    assert flags("coach") == (True, True)


def test_lists_show_rating_summary_and_filter_by_rating(world, db):
    m, clip, clip2 = world["match"], world["clip"], world["clip2"]
    clip3 = Clip(match_id=m.id, video_id=clip.video.id, time_sec=300)
    db.add(clip3)
    db.commit()
    for who, verdict in (("coach", "correct"), ("coach2", "correct"), ("admin_coach", "debatable")):
        add_rating(db, clip, world["users"][who], verdict)
    add_rating(db, clip2, world["users"]["coach"], "incorrect")
    client = world["clients"]["referee"]

    stats = clip_list.clip_stats(db, [clip, clip2, clip3])
    assert stats[clip.id].ratings == [("correct", 2), ("debatable", 1)] and stats[clip2.id].ratings == [("incorrect", 1)]
    assert stats[clip3.id].ratings == []
    library = {item["id"]: item["ratings"] for item in client.get("/api/frontend/clips", params={"match_id": m.id}).json()["items"]}
    assert library == {clip.id: 3, clip2.id: 1, clip3.id: 0}

    def listed(**params):
        items = client.get("/api/frontend/clips", params={"match_id": m.id, **params}).json()["items"]
        return {item["id"] for item in items}

    everything = {clip.id, clip2.id, clip3.id}
    assert listed() == everything
    assert listed(rating="correct") == {clip.id}
    assert listed(rating="debatable") == {clip.id}
    assert listed(rating="incorrect") == {clip2.id}
    assert listed(rating="any") == {clip.id, clip2.id}
    assert listed(rating="none") == {clip3.id}
    assert listed(rating="bzdura") == everything
    tab = client.get(f"/api/frontend/matches/{m.id}", params={"rating": "none"}).json()["clips"]
    assert [item["id"] for item in tab["items"]] == [clip3.id] and tab["filters"]["rating"] == "none"


def test_clip_lists_do_not_run_per_clip_queries_for_ratings_and_comments(world, db):
    m, v = world["match"], world["clip"].video

    def populate(n):
        for i in range(n):
            c = Clip(match_id=m.id, video_id=v.id, time_sec=400 + i)
            db.add(c)
            db.commit()
            add_rating(db, c, world["users"]["coach"], "correct")
            add_comment(db, world["users"]["admin"], clip=c)

    def count_queries(url):
        statements = []
        listener = lambda conn, cur, stmt, *a: statements.append(stmt)  # noqa: E731
        event.listen(engine, "before_cursor_execute", listener)
        try:
            assert world["clients"]["coach"].get(url).status_code == 200
        finally:
            event.remove(engine, "before_cursor_execute", listener)
        return len(statements)

    urls = ("/api/frontend/clips", f"/api/frontend/matches/{m.id}")
    populate(2)
    small = {u: count_queries(u) for u in urls}
    populate(15)
    large = {u: count_queries(u) for u in urls}
    assert large == small


SCOPES = ("clip", "match")


def comment_url(world, scope, suffix=""):
    base = f"/clips/{world['clip'].id}" if scope == "clip" else f"/matches/{world['match'].id}"
    return f"{base}/comments{suffix}"


def comment_of(db, scope, world, author, body="Treść"):
    return add_comment(db, author, body, **({"clip": world["clip"]} if scope == "clip" else {"match": world["match"]}))


def listed_comments(client, world, scope, **params):
    r = client.get(comment_url(world, scope), params=params, headers=JSON)
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.parametrize("scope", SCOPES)
@pytest.mark.parametrize("who", ["admin", "coach", "referee", "admin_coach", "referee_coach", "norole"])
def test_everyone_logged_in_comments(world, db, scope, who):
    r = world["clients"][who].post(comment_url(world, scope), data={"body": "Mój głos"}, headers=JSON)
    assert r.status_code == 204
    comment = db.scalar(select(Comment))
    assert comment.author_id == world["users"][who].id and comment.body == "Mój głos"
    assert (comment.clip_id is not None) == (scope == "clip") and (comment.match_id is not None) == (scope == "match")


@pytest.mark.parametrize("scope", SCOPES)
def test_comment_routes_need_login_and_csrf(world, db, anon_client, scope):
    comment = comment_of(db, scope, world, world["users"]["coach"])
    for suffix in ("", f"/{comment.id}/edit", f"/{comment.id}/delete"):
        assert anon_client.post(comment_url(world, scope, suffix), data={"body": "x"}, headers=JSON).status_code == 401, suffix
    for suffix in ("", f"/{comment.id}/edit", f"/{comment.id}/delete"):
        client = world["clients"]["coach"]
        token = client.headers.pop("X-CSRF-Token")
        assert client.post(comment_url(world, scope, suffix), data={"body": "x"}, headers=JSON).status_code == 403, suffix
        client.headers["X-CSRF-Token"] = token
    db.expire_all()
    assert db.query(Comment).count() == 1 and db.get(Comment, comment.id).body == "Treść"


@pytest.mark.parametrize("scope", SCOPES)
def test_anonymous_cannot_comment(world, db, anon_client, scope):
    r = anon_client.post(comment_url(world, scope), data={"body": "x"}, headers=JSON)
    assert r.status_code == 401 and db.scalar(select(Comment)) is None
    assert anon_client.get(comment_url(world, scope), headers=JSON).status_code == 401


@pytest.mark.parametrize("scope", SCOPES)
@pytest.mark.parametrize("who,allowed", [
    ("coach", True),
    ("admin", False),
    ("admin_coach", False),
    ("coach2", False),
    ("referee", False),
    ("norole", False),
])
def test_only_the_author_edits_a_comment(world, db, scope, who, allowed):
    comment = comment_of(db, scope, world, world["users"]["coach"], "Pierwotny")
    client = world["clients"][who]
    r = client.post(comment_url(world, scope, f"/{comment.id}/edit"), data={"body": "Zmieniony"}, headers=JSON)
    assert r.status_code == (204 if allowed else 403), who
    db.expire_all()
    stored = db.get(Comment, comment.id)
    assert (stored.body, stored.edited_at is not None) == (("Zmieniony", True) if allowed else ("Pierwotny", False))
    (shown,) = listed_comments(client, world, scope)["items"]
    assert shown["can_edit"] is allowed and shown["text"] == stored.body


@pytest.mark.parametrize("scope", SCOPES)
@pytest.mark.parametrize("who,allowed", [
    ("coach", True), ("admin", True), ("admin_coach", True),
    ("coach2", False), ("referee", False), ("referee_coach", False), ("norole", False),
])
def test_author_or_admin_deletes_a_comment(world, db, scope, who, allowed):
    comment_id = comment_of(db, scope, world, world["users"]["coach"]).id
    (shown,) = listed_comments(world["clients"][who], world, scope)["items"]
    assert shown["can_delete"] is allowed
    r = world["clients"][who].post(comment_url(world, scope, f"/{comment_id}/delete"), headers=JSON)
    assert r.status_code == (204 if allowed else 403), who
    db.expire_all()
    assert (db.scalar(select(Comment).where(Comment.id == comment_id)) is None) == allowed


def test_comment_must_belong_to_the_clip_or_match_from_url(world, db):
    clip_comment = add_comment(db, world["users"]["coach"], "Pod klipem", clip=world["clip"])
    match_comment = add_comment(db, world["users"]["coach"], "Pod meczem", match=world["match"])
    other_clip_comment = add_comment(db, world["users"]["coach"], "Inny klip", clip=world["other_clip"])
    coach = world["clients"]["coach"]
    admin = world["clients"]["admin"]
    wrong = [
        (f"/clips/{world['clip2'].id}", clip_comment), (f"/clips/{world['clip'].id}", match_comment),
        (f"/matches/{world['match'].id}", clip_comment), (f"/matches/{world['other_match'].id}", match_comment),
        (f"/clips/{world['clip'].id}", other_clip_comment), (f"/clips/{world['clip'].id}", None),
    ]
    for base, comment in wrong:
        cid = comment.id if comment else 99999
        for client in (coach, admin):
            assert client.post(f"{base}/comments/{cid}/edit", data={"body": "Podmiana"}, headers=JSON).status_code == 404, (base, cid)
            assert client.post(f"{base}/comments/{cid}/delete", headers=JSON).status_code == 404, (base, cid)
    db.expire_all()
    assert db.query(Comment).count() == 3
    assert {c.body for c in db.scalars(select(Comment))} == {"Pod klipem", "Pod meczem", "Inny klip"}
    assert coach.post("/clips/99999/comments", data={"body": "x"}, headers=JSON).status_code == 404
    assert coach.post("/matches/99999/comments", data={"body": "x"}, headers=JSON).status_code == 404


@pytest.mark.parametrize("scope", SCOPES)
def test_comment_body_validation(world, db, scope):
    client = world["clients"]["coach"]
    for body in ("", "   ", "\n\t \r\n"):
        r = client.post(comment_url(world, scope), data={"body": body}, headers=JSON)
        assert r.status_code == 422 and "wpisz treść" in r.json()["detail"], repr(body)
    r = client.post(comment_url(world, scope), data={"body": "z" * 5001}, headers=JSON)
    assert r.status_code == 422 and "najwyżej 5000 znaków" in r.json()["detail"]
    assert db.scalar(select(Comment)) is None
    assert client.post(comment_url(world, scope), data={"body": "z" * 5000}, headers=JSON).status_code == 204
    # the limit is counted after normalising line endings (the browser sends CRLF)
    assert client.post(comment_url(world, scope), data={"body": "a\r\n" * 2499 + "b"}, headers=JSON).status_code == 204
    assert db.query(Comment).count() == 2


@pytest.mark.parametrize("scope", SCOPES)
def test_comment_edit_validation_keeps_comment_and_shows_error(world, db, scope):
    comment = comment_of(db, scope, world, world["users"]["coach"], "Pierwotny")
    client = world["clients"]["coach"]
    url = comment_url(world, scope, f"/{comment.id}/edit")
    r = client.post(url, data={"body": "  "}, headers=JSON)
    assert r.status_code == 422 and "wpisz treść" in r.json()["detail"]
    r = client.post(url, data={"body": "y" * 5001}, headers=JSON)
    assert r.status_code == 422 and "najwyżej 5000 znaków" in r.json()["detail"]
    db.expire_all()
    stored = db.get(Comment, comment.id)
    assert stored.body == "Pierwotny" and stored.edited_at is None


@pytest.mark.parametrize("scope", SCOPES)
def test_comment_is_trimmed_and_keeps_line_breaks_and_markup_verbatim(world, db, scope):
    """The API returns the text as stored; escaping is the client's job (Vue interpolation)."""
    client = world["clients"]["coach"]
    body = '  <script>alert(1)</script> & "cytat"\r\ndruga linia\n\n\ntrzecia  '
    client.post(comment_url(world, scope), data={"body": body}, headers=JSON)
    expected = '<script>alert(1)</script> & "cytat"\ndruga linia\n\n\ntrzecia'
    assert db.scalar(select(Comment)).body == expected
    assert [item["text"] for item in listed_comments(client, world, scope)["items"]] == [expected]


@pytest.mark.parametrize("scope", SCOPES)
def test_comment_edit_sets_edited_marker_only_on_real_change(world, db, scope):
    comment = comment_of(db, scope, world, world["users"]["coach"], "Pierwotny")
    client = world["clients"]["coach"]
    url = comment_url(world, scope, f"/{comment.id}/edit")
    client.post(url, data={"body": "Pierwotny  "}, headers=JSON)
    db.expire_all()
    assert db.get(Comment, comment.id).edited_at is None
    client.post(url, data={"body": "Poprawiony"}, headers=JSON)
    db.expire_all()
    assert db.get(Comment, comment.id).edited_at is not None
    assert [item["text"] for item in listed_comments(client, world, scope)["items"]] == ["Poprawiony"]


def test_comment_lists_are_scoped_and_ordered_with_authors(world, db):
    add_comment(db, world["users"]["coach"], "Pierwszy", match=world["match"])
    add_comment(db, world["users"]["admin"], "Drugi", match=world["match"])
    add_comment(db, world["users"]["coach"], "Do klipu", clip=world["clip"])
    referee = world["clients"]["referee"]
    match_items = listed_comments(referee, world, "match")["items"]
    assert [(i["text"], i["author"]) for i in match_items] == [("Pierwszy", "Osoba coach"), ("Drugi", "Osoba admin")]
    assert [i["text"] for i in listed_comments(referee, world, "clip")["items"]] == ["Do klipu"]
    assert [i["text"] for i in clip_json(referee, world["clip"])["comments"]] == ["Do klipu"]
    mine = add_comment(db, world["member"][1], "Mój", match=world["match"])
    items = {i["id"]: i for i in listed_comments(world["member"][0], world, "match")["items"]}
    assert items[mine.id]["can_edit"] and items[mine.id]["can_delete"]
    foreign = [i for key, i in items.items() if key != mine.id]
    assert foreign and not any(i["can_edit"] or i["can_delete"] for i in foreign)


def test_deleting_a_clip_removes_its_comments_and_ratings(world, db):
    clip, other = world["clip"], world["clip2"]
    add_rating(db, clip, world["users"]["coach"])
    add_rating(db, other, world["users"]["coach"])
    add_comment(db, world["users"]["coach"], "Do skasowania", clip=clip)
    keep = add_comment(db, world["users"]["coach"], "Zostaje", clip=other)
    r = world["clients"]["admin"].post(f"/clips/{clip.id}/delete", headers=JSON)
    assert r.status_code == 204
    db.expire_all()
    assert [c.body for c in db.scalars(select(Comment))] == ["Zostaje"] and db.get(Comment, keep.id)
    assert [r_.clip_id for r_ in db.scalars(select(Rating))] == [other.id]


def test_deleting_a_match_removes_match_and_clip_comments_and_ratings(world, db):
    add_rating(db, world["clip"], world["users"]["coach"])
    add_rating(db, world["other_clip"], world["users"]["coach"])
    add_comment(db, world["users"]["coach"], "Mecz", match=world["match"])
    add_comment(db, world["users"]["coach"], "Klip", clip=world["clip"])
    keep = add_comment(db, world["users"]["coach"], "Inny mecz", match=world["other_match"])
    r = world["clients"]["admin"].post(f"/matches/{world['match'].id}/delete", headers=JSON)
    assert r.status_code == 204
    db.expire_all()
    assert [c.id for c in db.scalars(select(Comment))] == [keep.id]
    assert [r_.clip_id for r_ in db.scalars(select(Rating))] == [world["other_clip"].id]


def test_database_level_cascades_work_with_foreign_keys_on(world, db):
    """The cascade also works in the DB (ON DELETE CASCADE, PRAGMA foreign_keys=ON), not only in the
    ORM.
    """
    from sqlalchemy import delete, text
    assert db.execute(text("PRAGMA foreign_keys")).scalar() == 1
    add_rating(db, world["clip"], world["users"]["coach"])
    add_comment(db, world["users"]["coach"], "K", clip=world["clip"])
    add_comment(db, world["users"]["coach"], "M", match=world["match"])
    db.execute(delete(Match).where(Match.id == world["match"].id))
    db.commit()
    assert db.query(Comment).count() == 0 and db.query(Rating).count() == 0 and db.query(Clip).filter_by(match_id=world["match"].id).count() == 0


def test_accounts_with_ratings_or_comments_cannot_be_deleted(world, db):
    """Users are never deleted (the admin panel only deactivates), but the DB protects ratings and
    comments anyway: ratings.coach_id and comments.author_id have no ON DELETE, so deleting an
    account is rejected.
    """
    coach = world["users"]["coach"]
    add_rating(db, world["clip"], coach)
    add_comment(db, coach, "Treść", match=world["match"])
    db.expunge_all()
    with pytest.raises(IntegrityError):
        db.delete(db.get(User, coach.id))
        db.flush()
    db.rollback()
    assert db.get(User, coach.id) is not None


@pytest.mark.parametrize("scope", SCOPES)
def test_only_the_newest_comments_load_and_older_ones_come_on_request(world, db, scope, monkeypatch):
    monkeypatch.setattr(config, "COMMENT_PAGE_SIZE", 3)
    coach = world["users"]["coach"]
    ids = [comment_of(db, scope, world, coach, f"Treść {n}").id for n in range(1, 8)]
    client = world["clients"]["coach"]

    def bodies(page):
        return [item["text"] for item in page["items"]]

    newest = listed_comments(client, world, scope)
    assert bodies(newest) == ["Treść 5", "Treść 6", "Treść 7"] and newest["older_before"] == ids[4]
    if scope == "clip":
        detail = clip_json(client, world["clip"])
        assert [c["text"] for c in detail["comments"]] == bodies(newest) and detail["older_before"] == ids[4]
    older = listed_comments(client, world, scope, before=ids[4])
    assert bodies(older) == ["Treść 2", "Treść 3", "Treść 4"] and older["older_before"] == ids[1]  # one more batch is left
    last = listed_comments(client, world, scope, before=ids[1])
    assert bodies(last) == ["Treść 1"] and last["older_before"] is None


@pytest.mark.parametrize("scope", SCOPES)
def test_adding_and_deleting_still_work_with_older_comments_hidden(world, db, scope, monkeypatch):
    monkeypatch.setattr(config, "COMMENT_PAGE_SIZE", 2)
    coach = world["users"]["coach"]
    first = [comment_of(db, scope, world, coach, f"Stary {n}") for n in range(2)]
    client = world["clients"]["coach"]
    assert client.post(comment_url(world, scope), data={"body": "Nowy"}, headers=JSON).status_code == 204
    shown = listed_comments(client, world, scope)
    assert [i["text"] for i in shown["items"]] == ["Stary 1", "Nowy"] and shown["older_before"] == first[1].id
    assert client.post(comment_url(world, scope, f"/{first[1].id}/delete"), headers=JSON).status_code == 204
    shown = listed_comments(client, world, scope)
    assert [i["text"] for i in shown["items"]] == ["Stary 0", "Nowy"] and shown["older_before"] is None
