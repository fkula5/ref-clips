import inspect
import sys

import pytest
from sqlalchemy import select

from app import permissions as p
from app.models import (Clip, Comment, GroupMember, Match, MatchOfficial, Notification, Rating, SelfAssessment,
                        ShareLink, ShareLinkClip, Sheet, TrainingGroup, TrainingSet, User, Video, Workspace)
from tests.helpers import (JSON, TUS, category_named, give_roles, make_match, make_ready_video, make_user, mark_periods, tus_create,
                           tus_metadata)

ME = 10
OTHER = 99
WS = 1

ROLE_SETS = {
    "brak ról": (),
    "admin": ("admin",),
    "coach": ("coach",),
    "referee": ("referee",),
    "admin+coach": ("admin", "coach"),
    "admin+referee": ("admin", "referee"),
    "coach+referee": ("coach", "referee"),
}


def user(roles, *, active=True) -> User:
    u = User(id=ME, email="u@example.com", name="U", is_active=active)
    give_roles(u, roles, WS)
    return u


def match(*, in_crew=False, owner=OTHER, extra_crew=True) -> Match:
    m = Match(created_by=owner, workspace_id=WS)
    m.officials = [MatchOfficial(function="CC", user_id=ME if in_crew else OTHER)]
    if extra_crew:
        m.officials.append(MatchOfficial(function="U1", name="Wpisany Sędzia"))
    return m


def clip(*, in_crew=False, author=OTHER) -> Clip:
    return Clip(match=match(in_crew=in_crew), author_id=author)


def alone(*, in_clip=False, owner=OTHER) -> Match:
    """The hidden carrier of a clip without a match: one crew slot, created by the clip's author."""
    m = Match(created_by=owner, standalone=True, workspace_id=WS)
    m.officials = [MatchOfficial(function="CC", user_id=ME if in_clip else OTHER)]
    return m


def sheet(*, author=OTHER, published=False, in_crew=False) -> Sheet:
    return Sheet(match=match(in_crew=in_crew), coach_id=author, status="published" if published else "draft",
                 workspace_id=WS)


def rating(*, coach=OTHER) -> Rating:
    return Rating(clip=clip(), coach_id=coach, workspace_id=WS)


def workspace(*, coordinator=OTHER) -> Workspace:
    return Workspace(id=WS, name="W", coordinator_id=coordinator)


def member(*roles, ident=OTHER) -> User:
    other = User(id=ident, email="m@example.com", name="M", is_active=True)
    give_roles(other, roles, WS)
    return other


def self_assessment(*, author=OTHER, submitted=False) -> SelfAssessment:
    return SelfAssessment(match=match(), user_id=author, status="submitted" if submitted else "draft",
                          workspace_id=WS)


def group(role=None) -> TrainingGroup:
    """`role`: my role in the group, or None when I am not in it."""
    g = TrainingGroup(name="G", workspace_id=WS)
    g.members = [GroupMember(user_id=OTHER, role="coach")]
    if role:
        g.members.append(GroupMember(user_id=ME, role=role))
    return g


# (rule name, function(user, context), {role set: expected result})
# The context is a list of scenarios; the expectation is a tuple of results for them.
def _row(name, check, scenarios, **expected):
    return pytest.param(name, check, scenarios, expected, id=name)


ROWS = [
    _row("zarządzanie kontami", lambda u, _: p.can_manage_users(u), [None],
         **{"brak ról": (False,), "admin": (True,), "coach": (False,), "referee": (False,),
            "admin+coach": (True,), "admin+referee": (True,), "coach+referee": (False,)}),
    _row("słownik kategorii", lambda u, _: p.can_manage_categories(u), [None],
         **{"brak ról": (False,), "admin": (True,), "coach": (False,), "referee": (False,),
            "admin+coach": (True,), "admin+referee": (True,), "coach+referee": (False,)}),
    _row("panel administracji", lambda u, _: p.can_access_admin(u), [None],
         **{"brak ról": (False,), "admin": (True,), "coach": (False,), "referee": (False,),
            "admin+coach": (True,), "admin+referee": (True,), "coach+referee": (False,)}),
    _row("retencja i dysk", lambda u, _: p.can_manage_retention(u), [None],
         **{"brak ról": (False,), "admin": (True,), "coach": (False,), "referee": (False,),
            "admin+coach": (True,), "admin+referee": (True,), "coach+referee": (False,)}),
    _row("dziennik aktywności", lambda u, _: p.can_view_audit(u), [None],
         **{"brak ról": (False,), "admin": (True,), "coach": (False,), "referee": (False,),
            "admin+coach": (True,), "admin+referee": (True,), "coach+referee": (False,)}),
    _row("trwające (wgrywanie i konwersje)", lambda u, _: p.can_view_activity(u), [None],
         **{"brak ról": (False,), "admin": (True,), "coach": (False,), "referee": (False,),
            "admin+coach": (True,), "admin+referee": (True,), "coach+referee": (False,)}),
    _row("elementy arkusza", lambda u, _: p.can_manage_sheet_elements(u), [None],
         **{"brak ról": (False,), "admin": (True,), "coach": (False,), "referee": (False,),
            "admin+coach": (True,), "admin+referee": (True,), "coach+referee": (False,)}),
    _row("słownik lig", lambda u, _: p.can_manage_leagues(u), [None],
         **{"brak ról": (False,), "admin": (True,), "coach": (False,), "referee": (False,),
            "admin+coach": (True,), "admin+referee": (True,), "coach+referee": (False,)}),
    _row("słownik tagów", lambda u, _: p.can_manage_tags(u), [None],
         **{"brak ról": (False,), "admin": (True,), "coach": (False,), "referee": (False,),
            "admin+coach": (True,), "admin+referee": (True,), "coach+referee": (False,)}),
    _row("przeglądanie", lambda u, _: p.can_view(u), [None],
         **{k: (True,) for k in ROLE_SETS}),
    _row("nowy mecz (formularz)", lambda u, _: p.can_create_match(u, WS), [None],
         **{"brak ról": (False,), "admin": (True,), "coach": (True,), "referee": (True,),
            "admin+coach": (True,), "admin+referee": (True,), "coach+referee": (True,)}),
    # 4b. a referee may save only with themself in the crew; scenarios: me in the crew / without me
    _row("zapis meczu z obsadą", lambda u, ids: p.can_save_match(u, WS, ids), [[ME, None], [OTHER, None], []],
         **{"brak ról": (False, False, False), "admin": (True, True, True), "coach": (True, True, True),
            "referee": (True, False, False), "admin+coach": (True, True, True),
            "admin+referee": (True, True, True), "coach+referee": (True, True, True)}),
    # 4c. scenarios: I am in the crew / I am not
    _row("wgrywanie do meczu", lambda u, m: p.can_upload_to_match(u, m),
         [match(in_crew=True), match(in_crew=False)],
         **{"brak ról": (False, False), "admin": (True, True), "coach": (True, True),
            "referee": (True, False), "admin+coach": (True, True), "admin+referee": (True, True),
            "coach+referee": (True, True)}),
    _row("protokół meczu (dodawanie i usuwanie)", lambda u, m: p.can_manage_scoresheet(u, m),
         [match(in_crew=True), match(in_crew=False)],
         **{"brak ról": (False, False), "admin": (True, True), "coach": (True, True),
            "referee": (True, False), "admin+coach": (True, True), "admin+referee": (True, True),
            "coach+referee": (True, True)}),
    _row("pobieranie nagrania", lambda u, m: p.can_download_recording(u, m),
         [match(in_crew=True), match(in_crew=False)],
         **{"brak ról": (False, False), "admin": (True, True), "coach": (True, True),
            "referee": (True, False), "admin+coach": (True, True), "admin+referee": (True, True),
            "coach+referee": (True, True)}),
    _row("tworzenie klipów", lambda u, m: p.can_manage_clips(u, m),
         [match(in_crew=True), match(in_crew=False)],
         **{"brak ról": (False, False), "admin": (True, True), "coach": (True, True),
            "referee": (True, False), "admin+coach": (True, True), "admin+referee": (True, True),
            "coach+referee": (True, True)}),
    _row("opisywanie klipów", lambda u, c: p.can_describe_clip(u, c),
         [clip(in_crew=True), clip(in_crew=False)],
         **{"brak ról": (False, False), "admin": (True, True), "coach": (True, True),
            "referee": (True, False), "admin+coach": (True, True), "admin+referee": (True, True),
            "coach+referee": (True, True)}),
    _row("dodawanie klipu bez meczu", lambda u, _: p.can_add_standalone_clip(u, WS), [None],
         **{"brak ról": (False,), "admin": (True,), "coach": (True,), "referee": (True,),
            "admin+coach": (True,), "admin+referee": (True,), "coach+referee": (True,)}),
    # own (author) / the referee in the clip / foreign
    _row("opisywanie klipu bez meczu", lambda u, m: p.can_manage_clips(u, m),
         [alone(owner=ME), alone(in_clip=True), alone()],
         **{"brak ról": (False, False, False), "admin": (True, True, True), "coach": (True, True, True),
            "referee": (True, True, False), "admin+coach": (True, True, True),
            "admin+referee": (True, True, True), "coach+referee": (True, True, True)}),
    _row("zmiana ligi i sędziego klipu bez meczu", lambda u, c: p.can_edit_standalone_clip(u, c),
         [clip(author=ME), clip(author=OTHER)],
         **{"brak ról": (False, False), "admin": (True, True), "coach": (True, True),
            "referee": (True, False), "admin+coach": (True, True), "admin+referee": (True, True),
            "coach+referee": (True, True)}),
    _row("ocena klipu", lambda u, c: p.can_rate(u, c.match.workspace_id), [clip()],
         **{"brak ról": (False,), "admin": (False,), "coach": (True,), "referee": (False,),
            "admin+coach": (True,), "admin+referee": (False,), "coach+referee": (True,)}),
    _row("komentowanie", lambda u, _: p.can_comment(u), [None],
         **{k: (True,) for k in ROLE_SETS}),
    # 8a. scenarios: own / foreign
    _row("edycja meczu", lambda u, m: p.can_edit_match(u, m),
         [match(owner=ME), match(owner=OTHER)],
         **{"brak ról": (False, False), "admin": (True, True), "coach": (True, False),
            "referee": (True, False), "admin+coach": (True, True), "admin+referee": (True, True),
            "coach+referee": (True, False)}),
    _row("usuwanie meczu", lambda u, m: p.can_delete_match(u, m),
         [match(owner=ME), match(owner=OTHER)],
         **{"brak ról": (False, False), "admin": (True, True), "coach": (True, False),
            "referee": (True, False), "admin+coach": (True, True), "admin+referee": (True, True),
            "coach+referee": (True, False)}),
    _row("usuwanie nagrania", lambda u, v: p.can_delete_video(u, v),
         [Video(created_by=ME, match=match(owner=OTHER)), Video(created_by=OTHER, match=match(owner=ME)),
          Video(created_by=OTHER, match=match(owner=OTHER))],
         **{"brak ról": (False, False, False), "admin": (True, True, True), "coach": (True, True, False),
            "referee": (True, True, False), "admin+coach": (True, True, True),
            "admin+referee": (True, True, True), "coach+referee": (True, True, False)}),
    _row("usuwanie klipu", lambda u, c: p.can_delete_clip(u, c),
         [clip(author=ME), clip(author=OTHER)],
         **{"brak ról": (False, False), "admin": (True, True), "coach": (True, False),
            "referee": (True, False), "admin+coach": (True, True), "admin+referee": (True, True),
            "coach+referee": (True, False)}),
    _row("tagowanie klipu", lambda u, c: p.can_tag_clip(u, c),
         [clip(author=ME), clip(author=OTHER)],
         **{"brak ról": (False, False), "admin": (True, True), "coach": (True, True),
            "referee": (True, False), "admin+coach": (True, True), "admin+referee": (True, True),
            "coach+referee": (True, True)}),
    _row("udostępnianie klipu", lambda u, c: p.can_share_clip(u, c),
         [clip(author=ME), clip(author=OTHER)],
         **{"brak ról": (False, False), "admin": (True, True), "coach": (True, True),
            "referee": (True, False), "admin+coach": (True, True), "admin+referee": (True, True),
            "coach+referee": (True, True)}),
    _row("udostępnianie nagrania", lambda u, v: p.can_share_video(u, v),
         [Video(match=match(owner=ME)), Video(match=match(in_crew=True)), Video(match=match(owner=OTHER))],
         **{"brak ról": (False, False, False), "admin": (True, True, True), "coach": (True, True, True),
            "referee": (True, True, False), "admin+coach": (True, True, True),
            "admin+referee": (True, True, True), "coach+referee": (True, True, True)}),
    _row("unieważnienie linku", lambda u, link: p.can_revoke_share(u, link),
         [ShareLink(created_by=ME), ShareLink(created_by=OTHER)],
         **{"brak ról": (True, False), "admin": (True, True), "coach": (True, False),
            "referee": (True, False), "admin+coach": (True, True), "admin+referee": (True, True),
            "coach+referee": (True, False)}),
    _row("unieważnienie cudzego linku do treści organizacji", lambda u, link: p.can_revoke_share(u, link),
         [ShareLink(created_by=OTHER, video=Video(match=match(owner=OTHER))),
          ShareLink(created_by=OTHER, items=[ShareLinkClip(clip=clip(author=OTHER))])],
         **{"brak ról": (False, False), "admin": (True, True), "coach": (True, True),
            "referee": (False, False), "admin+coach": (True, True), "admin+referee": (True, True),
            "coach+referee": (True, True)}),
    # 8d. scenarios: own / foreign
    _row("edycja oceny", lambda u, r: p.can_edit_rating(u, r),
         [rating(coach=ME), rating()],
         **{"brak ról": (False, False), "admin": (True, True), "coach": (True, False),
            "referee": (False, False), "admin+coach": (True, True), "admin+referee": (True, True),
            "coach+referee": (True, False)}),
    _row("usuwanie oceny", lambda u, r: p.can_delete_rating(u, r),
         [rating(coach=ME), rating()],
         **{"brak ról": (False, False), "admin": (True, True), "coach": (True, False),
            "referee": (False, False), "admin+coach": (True, True), "admin+referee": (True, True),
            "coach+referee": (True, False)}),
    _row("edycja komentarza", lambda u, c: p.can_edit_comment(u, c),
         [Comment(author_id=ME), Comment(author_id=OTHER)],
         **{"brak ról": (True, False), "admin": (True, False), "coach": (True, False),
            "referee": (True, False), "admin+coach": (True, False), "admin+referee": (True, False),
            "coach+referee": (True, False)}),
    _row("usuwanie komentarza", lambda u, c: p.can_delete_comment(u, c),
         [Comment(author_id=ME), Comment(author_id=OTHER)],
         **{"brak ról": (True, False), "admin": (True, True), "coach": (True, False),
            "referee": (True, False), "admin+coach": (True, True), "admin+referee": (True, True),
            "coach+referee": (True, False)}),
    # 9. Qualifier assessment sheet: coach role only (the admin role alone is not enough, as with clip
    # ratings)
    _row("zakładanie arkusza", lambda u, m: p.can_create_sheet(u, m.workspace_id), [match()],
         **{"brak ról": (False,), "admin": (False,), "coach": (True,), "referee": (False,),
            "admin+coach": (True,), "admin+referee": (False,), "coach+referee": (True,)}),
    _row("edycja arkusza", lambda u, s: p.can_edit_sheet(u, s), [sheet(author=ME), sheet(author=OTHER)],
         **{k: (True, False) for k in ROLE_SETS}),
    _row("publikacja arkusza", lambda u, s: p.can_publish_sheet(u, s),
         [sheet(author=ME, published=True), sheet(author=OTHER)], **{k: (True, False) for k in ROLE_SETS}),
    # delete: the author while it is a draft, an admin always (own draft / own published / foreign draft
    # / foreign published)
    _row("usuwanie arkusza", lambda u, s: p.can_delete_sheet(u, s),
         [sheet(author=ME), sheet(author=ME, published=True), sheet(author=OTHER), sheet(author=OTHER, published=True)],
         **{"brak ról": (True, False, False, False), "admin": (True, True, True, True),
            "coach": (True, False, False, False), "referee": (True, False, False, False),
            "admin+coach": (True, True, True, True), "admin+referee": (True, True, True, True),
            "coach+referee": (True, False, False, False)}),
    # view: own draft / own published / foreign draft (I am in the crew) / foreign published (in the
    # crew)
    # / foreign published (not in the crew)
    _row("podgląd arkusza", lambda u, s: p.can_view_sheet(u, s),
         [sheet(author=ME), sheet(author=ME, published=True), sheet(in_crew=True),
          sheet(published=True, in_crew=True), sheet(published=True)],
         **{"brak ról": (True, True, False, True, False), "admin": (True, True, False, True, True),
            "coach": (True, True, False, True, True), "referee": (True, True, False, True, False),
            "admin+coach": (True, True, False, True, True), "admin+referee": (True, True, False, True, True),
            "coach+referee": (True, True, False, True, True)}),
    # self-assessment: starting needs a referee role and a place in the crew; the author edits and deletes only
    # a draft; coaches and admins see only submitted sheets; only an admin reopens
    _row("lista samoocen", lambda u, _: p.can_see_self_assessments(u, WS), [None],
         **{"brak ról": (False,), "admin": (True,), "coach": (True,), "referee": (True,),
            "admin+coach": (True,), "admin+referee": (True,), "coach+referee": (True,)}),
    _row("wysłane samooceny wszystkich", lambda u, _: p.can_view_submitted_self_assessments(u, WS), [None],
         **{"brak ról": (False,), "admin": (True,), "coach": (True,), "referee": (False,),
            "admin+coach": (True,), "admin+referee": (True,), "coach+referee": (True,)}),
    # in the crew / not in the crew
    _row("zakładanie samooceny", lambda u, m: p.can_fill_self_assessment(u, m, m.workspace_id),
         [match(in_crew=True), match()],
         **{"brak ról": (False, False), "admin": (False, False), "coach": (False, False),
            "referee": (True, False), "admin+coach": (False, False), "admin+referee": (True, False),
            "coach+referee": (True, False)}),
    _row("zakładanie samooceny spoza systemu", lambda u, _: p.can_create_standalone_self_assessment(u, WS), [None],
         **{"brak ról": (False,), "admin": (False,), "coach": (False,), "referee": (True,),
            "admin+coach": (False,), "admin+referee": (True,), "coach+referee": (True,)}),
    # own draft / own submitted / foreign draft
    _row("edycja samooceny", lambda u, s: p.can_edit_self_assessment(u, s),
         [self_assessment(author=ME), self_assessment(author=ME, submitted=True), self_assessment()],
         **{k: (True, False, False) for k in ROLE_SETS}),
    _row("usuwanie szkicu samooceny", lambda u, s: p.can_delete_self_assessment(u, s),
         [self_assessment(author=ME), self_assessment(author=ME, submitted=True), self_assessment()],
         **{k: (True, False, False) for k in ROLE_SETS}),
    # own draft / own submitted / foreign draft / foreign submitted
    _row("podgląd samooceny", lambda u, s: p.can_view_self_assessment(u, s),
         [self_assessment(author=ME), self_assessment(author=ME, submitted=True), self_assessment(),
          self_assessment(submitted=True)],
         **{"brak ról": (True, True, False, False), "admin": (True, True, False, True),
            "coach": (True, True, False, True), "referee": (True, True, False, False),
            "admin+coach": (True, True, False, True), "admin+referee": (True, True, False, True),
            "coach+referee": (True, True, False, True)}),
    # own submitted / foreign submitted / foreign draft / own draft
    _row("przywrócenie samooceny do edycji", lambda u, s: p.can_reopen_self_assessment(u, s),
         [self_assessment(author=ME, submitted=True), self_assessment(submitted=True), self_assessment(),
          self_assessment(author=ME)],
         **{"brak ról": (False,) * 4, "admin": (True, True, False, False), "coach": (False,) * 4,
            "referee": (False,) * 4, "admin+coach": (True, True, False, False),
            "admin+referee": (True, True, False, False), "coach+referee": (False,) * 4}),
    # groups; view and manage: I am its coach / I am only a referee in it / I am not in it
    _row("tworzenie grupy", lambda u, _: p.can_create_group(u, WS), [None],
         **{"brak ról": (False,), "admin": (True,), "coach": (True,), "referee": (False,),
            "admin+coach": (True,), "admin+referee": (True,), "coach+referee": (True,)}),
    _row("moje grupy", lambda u, _: p.can_see_my_groups(u), [None], **{k: (True,) for k in ROLE_SETS}),
    _row("podgląd grupy", lambda u, g: p.can_view_group(u, g), [group("coach"), group("referee"), group()],
         **{"brak ról": (False, False, False), "admin": (True, True, True), "coach": (True, False, False),
            "referee": (False, False, False), "admin+coach": (True, True, True), "admin+referee": (True, True, True),
            "coach+referee": (True, False, False)}),
    _row("zarządzanie grupą", lambda u, g: p.can_manage_group(u, g), [group("coach"), group("referee"), group()],
         **{"brak ról": (False, False, False), "admin": (True, True, True), "coach": (True, False, False),
            "referee": (False, False, False), "admin+coach": (True, True, True), "admin+referee": (True, True, True),
            "coach+referee": (True, False, False)}),
    _row("profil sędziego", lambda u, _: p.can_view_referee_profile(u), [None],
         **{"brak ról": (True,), "admin": (True,), "coach": (True,), "referee": (True,),
            "admin+coach": (True,), "admin+referee": (True,), "coach+referee": (True,)}),
    _row("własny profil sędziego", lambda u, _: p.has_own_referee_profile(u, WS), [None],
         **{"brak ról": (False,), "admin": (False,), "coach": (False,), "referee": (True,),
            "admin+coach": (False,), "admin+referee": (True,), "coach+referee": (True,)}),
    # training sets: any coach of the workspace or admin edits any of its sets
    *[_row(label, check, [None], **{"brak ról": (False,), "admin": (True,), "coach": (True,), "referee": (False,),
                                    "admin+coach": (True,), "admin+referee": (True,), "coach+referee": (True,)})
      for label, check in (("nowy zestaw", lambda u, _: p.can_create_set(u, WS)),
                           ("edycja zestawu", lambda u, _: p.can_edit_set(u, TrainingSet(workspace_id=WS))),
                           ("dodanie klipu do zestawu", lambda u, _: p.can_add_clip_to_set(u, clip())))],
    _row("sprawdzenie miejsca na pliki", lambda u, _: p.can_upload_somewhere(u), [None],
         **{"brak ról": (False,), "admin": (True,), "coach": (True,), "referee": (True,),
            "admin+coach": (True,), "admin+referee": (True,), "coach+referee": (True,)}),
    # workspace management; OTHER is the coordinator (what ME may do as one is in test_workspace_members)
    _row("organizacje: tworzenie i koordynator", lambda u, _: p.can_manage_workspaces(u), [None],
         **{"brak ról": (False,), "admin": (True,), "coach": (False,), "referee": (False,),
            "admin+coach": (True,), "admin+referee": (True,), "coach+referee": (False,)}),
    _row("lista osób w organizacji", lambda u, ws: p.can_view_members(u, ws), [workspace()],
         **{"brak ról": (False,), "admin": (True,), "coach": (True,), "referee": (False,),
            "admin+coach": (True,), "admin+referee": (True,), "coach+referee": (True,)}),
    # scenarios: a referee / the coordinator as the target
    _row("rola szkoleniowca", lambda u, m: p.can_change_coach_role(u, workspace(), m),
         [member("referee", ident=OTHER + 1), member()],
         **{"brak ról": (False, False), "admin": (True, False), "coach": (False, False), "referee": (False, False),
            "admin+coach": (True, False), "admin+referee": (True, False), "coach+referee": (False, False)}),
    _row("rola sędziego", lambda u, m: p.can_change_referee_role(u, workspace(), m),
         [member("referee", ident=OTHER + 1), member()],
         **{"brak ról": (False, False), "admin": (True, True), "coach": (True, False), "referee": (False, False),
            "admin+coach": (True, True), "admin+referee": (True, True), "coach+referee": (True, False)}),
    # scenarios: a referee / another coach / the coordinator
    _row("usuwanie z organizacji", lambda u, m: p.can_remove_member(u, workspace(), m),
         [member("referee", ident=OTHER + 1), member("coach", ident=OTHER + 2), member()],
         **{"brak ról": (False,) * 3, "admin": (True,) * 3, "coach": (True, False, False), "referee": (False,) * 3,
            "admin+coach": (True,) * 3, "admin+referee": (True,) * 3, "coach+referee": (True, False, False)}),
    # notifications: only the recipient (own / foreign)
    _row("podgląd powiadomienia", lambda u, n: p.can_view_notification(u, n),
         [Notification(recipient_id=ME), Notification(recipient_id=OTHER)], **{k: (True, False) for k in ROLE_SETS}),
]


@pytest.mark.parametrize("roles_name", list(ROLE_SETS))
@pytest.mark.parametrize("name,check,scenarios,expected", ROWS)
def test_permission_table(name, check, scenarios, expected, roles_name):
    u = user(ROLE_SETS[roles_name])
    got = tuple(check(u, scenario) for scenario in scenarios)
    assert got == expected[roles_name], f"{name} / {roles_name}"


def test_admin_home_is_the_first_area_the_user_may_open():
    assert p.admin_home_url(user(["admin"])) == "/admin/users"
    assert p.admin_home_url(user(["admin", "coach"])) == "/admin/users"
    assert p.admin_home_url(user(["coach"])) is None
    assert p.admin_home_url(user(["referee"])) is None and p.admin_home_url(None) is None


def test_table_covers_every_permission_function():
    source = inspect.getsource(sys.modules[__name__])
    missing = {n for n in dir(p) if n.startswith("can_") and f"p.{n}(" not in source}
    assert not missing, f"brak wierszy tabeli dla: {missing}"


def test_crew_membership_counts_only_accounts_not_typed_names():
    m = Match(created_by=OTHER)
    m.officials = [MatchOfficial(function="CC", name="U"), MatchOfficial(function="U1", user_id=OTHER)]
    referee = user(["referee"])
    assert not p.is_official(referee, m) and not p.can_manage_clips(referee, m)


def test_inactive_user_and_anonymous_have_no_access():
    inactive = user(["admin"], active=False)
    assert not p.can_view(inactive) and not p.can_comment(inactive)
    assert not p.can_view_notification(inactive, Notification(recipient_id=ME))
    assert not p.can_view_notification(None, Notification(recipient_id=ME))
    assert not p.can_view(None) and not p.can_manage_users(None) and not p.can_create_match(None, WS)
    assert not p.can_upload_to_match(None, match(in_crew=True))
    assert not p.can_manage_scoresheet(None, match(in_crew=True))
    assert not p.can_manage_scoresheet(inactive, match(in_crew=True))
    assert not p.can_download_recording(None, match(in_crew=True))
    assert not p.can_download_recording(inactive, match(in_crew=True))
    assert not p.can_share_clip(inactive, clip(author=ME)) and not p.can_share_clip(None, clip())
    assert not p.can_share_video(inactive, Video(match=match(owner=ME))) and not p.can_share_video(None, Video(match=match()))
    assert not p.can_revoke_share(inactive, ShareLink(created_by=ME)) and not p.can_revoke_share(None, ShareLink())
    own = sheet(author=ME, published=True, in_crew=True)
    assert not any(f(inactive, own) for f in (p.can_view_sheet, p.can_edit_sheet, p.can_delete_sheet))
    assert not p.can_view_sheet(None, own) and not p.can_create_sheet(None, WS)
    assert not p.can_manage_sheet_elements(None)
    mine = self_assessment(author=ME, submitted=True)
    assert not any(f(inactive, mine) for f in (p.can_view_self_assessment, p.can_edit_self_assessment,
                                               p.can_delete_self_assessment, p.can_reopen_self_assessment))
    assert not p.can_fill_self_assessment(inactive, match(in_crew=True), WS)
    assert not p.can_see_self_assessments(inactive, WS)
    assert not p.can_create_standalone_self_assessment(inactive, WS)
    assert not p.can_create_standalone_self_assessment(None, WS)
    assert not p.can_view_self_assessment(None, mine) and not p.can_view_submitted_self_assessments(None, WS)
    assert not any(f(inactive, group("coach")) for f in (p.can_view_group, p.can_manage_group))
    assert not p.can_create_group(inactive, WS) and not p.can_see_my_groups(None) and not p.can_view_group(None, group())
    assert not p.can_view_referee_profile(inactive) and not p.can_view_referee_profile(None)
    assert not p.has_own_referee_profile(user(["referee"], active=False), WS)


@pytest.fixture()
def world(db, make_client):
    member_client, member = make_client("referee", name="Sędzia Z Obsady")
    outsider_client, outsider = make_client("referee", name="Sędzia Spoza Obsady")
    coach_client, coach = make_client("coach", name="Trener")
    other_coach_client, other_coach = make_client("coach", name="Inny Trener")
    admin_client, admin = make_client("admin", name="Szef")
    m = make_match(db, officials=(("CC", member), ("U1", "Wpisany Sędzia")), created_by=coach)
    video = mark_periods(db, make_ready_video(db, m))
    clip = Clip(match_id=m.id, video_id=video.id, author_id=coach.id, time_sec=100)
    db.add(clip)
    db.commit()
    return dict(member=member_client, member_user=member, outsider=outsider_client,
                coach=coach_client, coach_user=coach, other_coach=other_coach_client,
                admin=admin_client, admin_user=admin, match=m, video=video, clip=clip)


def forbidden_requests(w):
    m, v, c = w["match"], w["video"], w["clip"]
    form = {"date": "2026-10-28", "cc_name": "A B", "u1_name": "C D"}
    return [
        ("spoza obsady: upload (tus)", "outsider", "post", "/uploads/", {"headers": {
            **TUS, "Upload-Length": "10", "Upload-Metadata": tus_metadata(filename="a.mp4", match_id=m.id)}}),
        ("spoza obsady: znacznik kwarty", "outsider", "post", f"/api/videos/{v.id}/marks", {"json": {"time_sec": 1}}),
        ("spoza obsady: nowy klip", "outsider", "post", f"/api/videos/{v.id}/quick-clip", {"json": {"time_sec": 5}}),
        ("spoza obsady: notatki", "outsider", "post", f"/videos/{v.id}/notes/commit", {"data": {"count": "0"}}),
        ("spoza obsady: pobranie nagrania", "outsider", "get", f"/videos/{v.id}/download", {}),
        ("spoza obsady: podgląd notatek", "outsider", "post", f"/api/videos/{v.id}/notes/preview", {"json": {"text": "1:00 CC aut"}}),
        ("spoza obsady: opis klipu", "outsider", "post", f"/clips/{c.id}/update", {"data": {"official": "team"}}),
        ("spoza obsady: ponowne cięcie", "outsider", "post", f"/clips/{c.id}/recut", {}),
        ("spoza obsady: nowy mecz bez siebie w obsadzie", "outsider", "post", "/matches", {"data": form}),
        ("z obsady: nowy mecz bez siebie w obsadzie", "member", "post", "/matches", {"data": form}),
        ("obcy szkoleniowiec: edycja meczu", "other_coach", "post", f"/matches/{m.id}", {"data": form}),
        ("obcy szkoleniowiec: formularz edycji", "other_coach", "get", f"/matches/{m.id}/edit", {}),
        ("obcy szkoleniowiec: usunięcie meczu", "other_coach", "post", f"/matches/{m.id}/delete", {}),
        ("sędzia spoza obsady: usunięcie meczu", "outsider", "post", f"/matches/{m.id}/delete", {}),
        ("obcy szkoleniowiec: usunięcie klipu", "other_coach", "post", f"/clips/{c.id}/delete", {}),
        ("obcy szkoleniowiec: usunięcie nagrania", "other_coach", "post", f"/videos/{v.id}/delete", {}),
        ("sędzia z obsady: usunięcie cudzego klipu", "member", "post", f"/clips/{c.id}/delete", {}),
        ("sędzia z obsady: usunięcie cudzego meczu", "member", "post", f"/matches/{m.id}/delete", {}),
        ("sędzia z obsady: edycja cudzego meczu", "member", "post", f"/matches/{m.id}", {"data": form}),
        ("szkoleniowiec: lista kont", "coach", "get", "/admin/users", {}),
        ("szkoleniowiec: nowe konto", "coach", "post", "/admin/users",
         {"data": {"email": "x@example.com", "name": "X", "roles": ["admin"]}}),
        ("sędzia: zmiana ról", "member", "post", f"/admin/users/{w['member_user'].id}/roles", {"data": {"roles": ["admin"]}}),
        ("sędzia: link resetu", "member", "post", f"/admin/users/{w['coach_user'].id}/invite", {}),
        ("sędzia: dezaktywacja", "outsider", "post", f"/admin/users/{w['coach_user'].id}/active", {"data": {"active": "0"}}),
        ("sędzia: lista kategorii", "outsider", "get", "/admin/categories", {}),
        ("sędzia: nowa kategoria", "member", "post", "/admin/categories", {"data": {"name": "X", "group": "Inne"}}),
        ("sędzia: zmiana kategorii", "member", "post", "/admin/categories/1/update", {"data": {"name": "X", "group": "Inne"}}),
        ("sędzia: dezaktywacja kategorii", "outsider", "post", "/admin/categories/1/active", {"data": {"active": "0"}}),
        ("sędzia: przesunięcie kategorii", "outsider", "post", "/admin/categories/1/move", {"data": {"direction": "up"}}),
        ("sędzia: usunięcie kategorii", "member", "post", "/admin/categories/1/delete", {}),
        ("szkoleniowiec: retencja i dysk", "coach", "get", "/admin/retention", {}),
        ("sędzia: zmiana retencji", "member", "post", "/admin/retention", {"data": {"days": "1", "recalculate": "1"}}),
        ("szkoleniowiec: ręczne usunięcie pełnego nagrania", "coach", "post", f"/admin/videos/{v.id}/purge", {}),
        ("sędzia z obsady: ręczne usunięcie pełnego nagrania", "member", "post", f"/admin/videos/{v.id}/purge", {}),
        ("sędzia z obsady: nowy arkusz", "member", "post", f"/matches/{m.id}/sheets", {}),
        ("sędzia spoza obsady: nowy arkusz", "outsider", "post", f"/matches/{m.id}/sheets", {}),
        ("sam admin: nowy arkusz", "admin", "post", f"/matches/{m.id}/sheets", {}),
        ("sędzia: lista elementów arkusza", "outsider", "get", "/admin/sheet-elements", {}),
        ("sędzia: nowy element arkusza", "member", "post", "/admin/sheet-elements", {"data": {"name": "X"}}),
        ("sędzia: zmiana elementu arkusza", "member", "post", "/admin/sheet-elements/1/update", {"data": {"name": "X"}}),
        ("sędzia: usunięcie elementu arkusza", "outsider", "post", "/admin/sheet-elements/1/delete", {}),
        ("sędzia: lista lig", "outsider", "get", "/admin/leagues", {}),
        ("sędzia: nowa liga", "member", "post", "/admin/leagues", {"data": {"name": "X"}}),
        ("sędzia: zmiana ligi", "member", "post", "/admin/leagues/1/update", {"data": {"name": "X"}}),
        ("sędzia: usunięcie ligi", "outsider", "post", "/admin/leagues/1/delete", {}),
    ]


def test_forbidden_requests_are_rejected_by_server(world, db):
    for label, who, method, url, kwargs in forbidden_requests(world):
        kwargs = {**kwargs, "headers": {**JSON, **kwargs.get("headers", {})}}
        r = getattr(world[who], method)(url, **kwargs, follow_redirects=False)
        assert r.status_code == 403, f"{label}: {r.status_code} {r.text[:120]}"
    db.expire_all()
    assert db.get(Match, world["match"].id) is not None
    assert db.get(Clip, world["clip"].id).described_at is None
    assert db.get(Video, world["video"].id).purged_at is None
    assert db.query(Video).count() == 1 and db.query(User).filter_by(email="x@example.com").count() == 0
    assert not db.get(User, world["member_user"].id).is_admin


def test_only_the_owner_and_an_admin_are_offered_the_match_delete(world):
    url = f"/api/frontend/matches/{world['match'].id}"
    flags = {who: world[who].get(url).json()["can_delete"] for who in ("coach", "admin", "other_coach", "member", "outsider")}
    assert flags == {"coach": True, "admin": True, "other_coach": False, "member": False, "outsider": False}


def test_user_without_roles_can_only_view_and_comment(make_client, db, world):
    client, _ = make_client()
    assert client.get("/api/frontend/matches").status_code == 200
    assert client.get("/api/frontend/matches?mine=1&level=II+liga").status_code == 200
    assert client.get(f"/api/frontend/matches/{world['match'].id}").status_code == 200
    assert client.post(f"/matches/{world['match'].id}/delete", headers=JSON).status_code == 403
    assert client.get("/matches/new", headers=JSON).status_code == 403
    assert client.post("/matches", data={"date": "2026-10-28"}, headers=JSON).status_code == 403
    assert client.post(f"/api/videos/{world['video'].id}/quick-clip", json={"time_sec": 5}).status_code == 403
    r = client.post(f"/clips/{world['clip'].id}/comments", data={"body": "Widzę i komentuję"}, headers=JSON)
    assert r.status_code == 204 and db.scalar(select(Comment)).body == "Widzę i komentuję"


def test_allowed_requests_for_crew_member(world, db):
    member = world["member"]
    m, v, c = world["match"], world["video"], world["clip"]
    r = member.post(f"/api/videos/{v.id}/quick-clip", json={"time_sec": 50, "text": "CC aut"})
    assert r.status_code == 200
    assert member.post(f"/api/videos/{v.id}/marks", json={"time_sec": 0, "period": "Q1"}).status_code == 200
    r = member.post(f"/clips/{c.id}/update", data={"official": "team", "category_id": str(category_named(db, "kroki"))},
                    headers=JSON)
    db.expire_all()
    assert r.status_code == 204 and db.get(Clip, c.id).whole_team
    assert member.post(f"/api/videos/{v.id}/notes/preview", json={"text": "1:00 CC aut"}).status_code == 200
    own = db.scalar(select(Clip).where(Clip.author_id == world["member_user"].id))
    assert member.post(f"/clips/{own.id}/delete", headers=JSON).status_code == 204
    assert member.post(f"/clips/{c.id}/delete", headers=JSON).status_code == 403


def test_referee_creates_match_only_with_self_in_crew(make_client, db):
    client, ref = make_client("referee", name="Rafał Sędzia")
    base = {"date": "2026-10-28", "level": "II liga", "cc_name": "A B", "u1_name": "C D"}
    assert client.post("/matches", data=base, headers=JSON).status_code == 403
    assert db.scalar(select(Match)) is None
    r = client.post("/matches", data={**base, "u1_user": str(ref.id), "u1_name": ""}, headers=JSON)
    assert r.status_code == 201
    created = db.scalar(select(Match))
    assert created.created_by == ref.id and created.official("U1").user_id == ref.id
    r = client.post(f"/matches/{created.id}", data=base, headers=JSON)
    assert r.status_code == 403
    db.refresh(created)
    assert created.official("U1").user_id == ref.id


def test_coach_and_admin_can_work_on_any_match(world, db):
    for who in ("other_coach", "admin"):
        client = world[who]
        r = client.post(f"/api/videos/{world['video'].id}/quick-clip", json={"time_sec": 10})
        assert r.status_code == 200, who
        assert client.post(f"/clips/{world['clip'].id}/update", headers=JSON,
                           data={"official": "team", "category_id": str(category_named(db, "aut"))}).status_code == 204
        assert tus_create(client, world["match"].id, 4).status_code == 201, who


def test_comment_deletion_rules(world, db):
    c = world["clip"]
    author_client = world["member"]
    r = author_client.post(f"/clips/{c.id}/comments", data={"body": "Mój komentarz"}, headers=JSON)
    assert r.status_code == 204
    comment = db.scalar(select(Comment))
    url = f"/clips/{c.id}/comments/{comment.id}/delete"
    assert world["other_coach"].post(url, headers=JSON).status_code == 403
    assert world["coach"].post(url, headers=JSON).status_code == 403
    assert db.get(Comment, comment.id) is not None
    assert world["admin"].post(url, headers=JSON).status_code == 204
    assert db.scalar(select(Comment)) is None
    world["coach"].post(f"/clips/{c.id}/comments", data={"body": "Komentarz trenera"}, headers=JSON)
    own = db.scalar(select(Comment))
    assert world["coach"].post(f"/clips/{c.id}/comments/{own.id}/delete", headers=JSON).status_code == 204
