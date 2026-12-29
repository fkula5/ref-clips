"""Accounts and memberships: admin is global (user_roles), coach and referee belong to a membership."""
import pytest
from sqlalchemy import select

from app import accounts
from app.models import (DEFAULT_WORKSPACE_ID, Match, TrainingGroup, TrainingSet, UserRole, Workspace,
                        WorkspaceMember, WorkspaceMemberRole)
from tests.helpers import PASSWORD, make_match, make_user

OTHER = 2


@pytest.fixture()
def other(db):
    db.add(Workspace(id=OTHER, name="RC 2026/27"))
    db.commit()


def _membership(db, user, workspace_id=DEFAULT_WORKSPACE_ID):
    status = db.scalars(select(WorkspaceMember.status).where(
        WorkspaceMember.workspace_id == workspace_id, WorkspaceMember.user_id == user.id)).all()
    roles = db.scalars(select(WorkspaceMemberRole.role).where(
        WorkspaceMemberRole.workspace_id == workspace_id, WorkspaceMemberRole.user_id == user.id)).all()
    return status, set(roles)


def _global_roles(db, user):
    return set(db.scalars(select(UserRole.role).where(UserRole.user_id == user.id)))


def test_a_database_built_from_the_models_has_the_default_workspace(db):
    assert [(w.id, w.name) for w in db.scalars(select(Workspace))] == [(1, "PZK")]


@pytest.mark.parametrize(("roles", "expected"), [
    (["referee"], {"referee"}), (["coach", "referee"], {"coach", "referee"}), (["admin"], set()),
    (["admin", "coach"], {"coach"}),
])
def test_a_new_account_joins_the_given_workspace_only(db, other, roles, expected):
    user = accounts.create_user(db, email="new@example.com", name="Nowy", roles=roles, workspace_id=OTHER)
    assert _membership(db, user, OTHER) == (["active"], expected)
    assert _membership(db, user) == ([], set())
    assert _global_roles(db, user) == set(roles) & {"admin"}


def test_a_role_change_writes_the_given_workspace_only(db, other):
    make_user(db, ["admin"], email="admin@example.com")
    user = make_user(db, ["referee"])
    user.set_member_roles(OTHER, ["coach"])
    db.commit()
    for roles, expected in ((["coach", "referee"], {"coach", "referee"}), (["coach"], {"coach"}),
                            (["admin"], set()), (["referee"], {"referee"})):
        accounts.update_roles(db, user, roles, workspace_id=DEFAULT_WORKSPACE_ID)
        assert _membership(db, user) == (["active"], expected)
        assert _global_roles(db, user) == set(roles) & {"admin"}
        assert _membership(db, user, OTHER) == (["active"], {"coach"})


def test_deactivation_keeps_the_membership(db):
    user = make_user(db, ["referee"])
    accounts.set_active(db, user, False)
    assert _membership(db, user) == (["active"], {"referee"})


def test_ensure_admin_covers_both_a_new_and_a_promoted_account(db):
    created, _ = accounts.ensure_admin(db, email="boss@example.com", name="Boss", password=PASSWORD)
    assert _membership(db, created) == (["active"], set()) and _global_roles(db, created) == {"admin"}
    coach = make_user(db, ["coach"])
    accounts.ensure_admin(db, email=coach.email, name=coach.name, password=PASSWORD)
    assert _membership(db, coach) == (["active"], {"coach"}) and _global_roles(db, coach) == {"admin"}


def test_a_role_change_does_not_add_a_removed_account_back(db):
    make_user(db, ["admin"], email="admin@example.com")
    user = make_user(db, ["referee"])
    user.member_rows = []
    db.commit()
    with pytest.raises(accounts.AccountError, match="nie należy"):
        accounts.update_roles(db, user, ["coach"], workspace_id=DEFAULT_WORKSPACE_ID)
    db.rollback()
    accounts.update_roles(db, user, ["admin"], workspace_id=DEFAULT_WORKSPACE_ID)
    assert _membership(db, user) == ([], set()) and _global_roles(db, user) == {"admin"}


def test_content_saved_without_a_workspace_lands_in_the_default_one(db):
    match = make_match(db)
    group, training_set = TrainingGroup(name="G"), TrainingSet(name="Z")
    db.add_all([group, training_set])
    db.commit()
    assert [db.get(Match, match.id).workspace_id, group.workspace_id, training_set.workspace_id] == [1, 1, 1]
