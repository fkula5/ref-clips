"""Roles add up: one role granting the right is enough. Routes enforce these via `auth.require(...)`;
templates only hide unavailable buttons.

Coach and referee are held per workspace. A rule about an object reads them in the object's workspace; a rule without
an object takes the `workspace_id` to read them in (the current one of the request). Only admin is global.
"""
from __future__ import annotations

from collections.abc import Iterable

from app import sharing

ADMIN, COACH, REFEREE = "admin", "coach", "referee"


def _has(user, workspace_id: int | None, *roles: str) -> bool:
    return user is not None and bool(user.roles_in(workspace_id) & set(roles))


def _is_admin(user) -> bool:
    return user is not None and user.is_admin


def is_official(user, match) -> bool:
    """Only a slot linked to an account counts."""
    return user is not None and any(o.user_id == user.id for o in match.officials)


def _staff_or_official(user, match) -> bool:
    ws = match.workspace_id
    return _has(user, ws, ADMIN, COACH) or (_has(user, ws, REFEREE) and is_official(user, match))


def can_manage_users(user) -> bool:
    return _is_admin(user)


# The dictionaries are shared by all workspaces, so no workspace role changes them.
def can_manage_categories(user) -> bool:
    return _is_admin(user)


def can_manage_sheet_elements(user) -> bool:
    return _is_admin(user)


def can_manage_leagues(user) -> bool:
    return _is_admin(user)


def can_manage_tags(user) -> bool:
    return _is_admin(user)


def can_manage_retention(user) -> bool:
    return _is_admin(user)


def can_manage_workspaces(user) -> bool:
    """Creating a workspace, naming its coordinator and adding existing accounts to it."""
    return _is_admin(user)


def can_view_members(user, workspace) -> bool:
    return can_view(user) and _has(user, workspace.id, ADMIN, COACH)


def _is_coordinator(user, workspace) -> bool:
    return workspace.coordinator_id == user.id and _has(user, workspace.id, COACH)


def can_change_coach_role(user, workspace, member) -> bool:
    """The coordinator has a coach's rights anyway, so there is nothing to give or take there."""
    return ((_is_admin(user) or _is_coordinator(user, workspace))
            and member.id != workspace.coordinator_id)


def can_change_referee_role(user, workspace, member) -> bool:
    if _is_admin(user) or _is_coordinator(user, workspace):
        return True
    return can_view_members(user, workspace) and member.id != workspace.coordinator_id


def can_remove_member(user, workspace, member) -> bool:
    """A coach removes neither coaches nor the coordinator; only an administrator removes the coordinator."""
    if _is_admin(user):
        return True
    if member.id == workspace.coordinator_id or not can_view_members(user, workspace):
        return False
    return _is_coordinator(user, workspace) or COACH not in member.membership(workspace.id).roles


def can_view_audit(user) -> bool:
    return _is_admin(user)


def can_view_activity(user) -> bool:
    return _is_admin(user)


def admin_home_url(user) -> str | None:
    """The first admin area the user may open, or None when there is none."""
    areas = (("/admin/users", can_manage_users), ("/admin/workspaces", can_manage_workspaces),
             ("/admin/categories", can_manage_categories),
             ("/admin/sheet-elements", can_manage_sheet_elements), ("/admin/leagues", can_manage_leagues),
             ("/admin/tags", can_manage_tags), ("/admin/retention", can_manage_retention), ("/admin/activity", can_view_activity),
             ("/admin/audit", can_view_audit))
    return next((url for url, check in areas if check(user)), None)


def can_access_admin(user) -> bool:
    return admin_home_url(user) is not None


def can_view(user) -> bool:
    return user is not None and bool(user.is_active)


def can_comment(user) -> bool:
    return can_view(user)


def can_edit_comment(user, comment) -> bool:
    return can_view(user) and comment.author_id == user.id


def can_delete_comment(user, comment) -> bool:
    return can_view(user) and (_is_admin(user) or comment.author_id == user.id)


def can_create_match(user, workspace_id: int | None) -> bool:
    return _has(user, workspace_id, ADMIN, COACH, REFEREE)


def can_save_match(user, workspace_id: int | None, official_user_ids: Iterable[int | None]) -> bool:
    if not can_create_match(user, workspace_id):
        return False
    if _has(user, workspace_id, ADMIN, COACH):
        return True
    return user.id in set(official_user_ids)


def can_upload_somewhere(user) -> bool:
    """The room left on the disk is the same for every workspace, so this one is not about a particular one."""
    return user is not None and bool(user.roles_anywhere())


def can_upload_to_match(user, match) -> bool:
    return _staff_or_official(user, match)


def can_manage_scoresheet(user, match) -> bool:
    """Upload and delete scoresheet files: the crew's referees, coaches and admins. Viewing needs only a login."""
    return can_view(user) and _staff_or_official(user, match)


def can_download_recording(user, match) -> bool:
    """Download the 720p working copy of a recording: the crew's referees, coaches and admins."""
    return can_view(user) and _staff_or_official(user, match)


def can_edit_match(user, match) -> bool:
    return _is_admin(user) or (_has(user, match.workspace_id, COACH, REFEREE) and match.created_by == user.id)


def can_delete_match(user, match) -> bool:
    """A published sheet or a submitted self-assessment goes with the match, so only an admin may remove such a
    match; otherwise a referee who created it could erase the assessment of their own work or a colleague's
    self-assessment. Rows of another workspace fall under `sharing.may_delete` instead.
    """
    if _is_admin(user):
        return True

    def own(rows):
        return [r for r in rows if not sharing.enabled() or r.workspace_id == match.workspace_id]

    return (can_edit_match(user, match) and not any(sheet.is_published for sheet in own(match.sheets))
            and not any(sa.is_submitted for sa in own(match.self_assessments))
            and sharing.may_delete(user, match))


def can_delete_video(user, video) -> bool:
    if _is_admin(user):
        return True
    return (_has(user, video.match.workspace_id, COACH, REFEREE)
            and user.id in (video.created_by, video.match.created_by) and sharing.may_delete(user, video))


def can_manage_clips(user, match) -> bool:
    """A clip without a match has no crew to speak of: its author (who created the hidden carrier match) and
    the referee in the clip count as the crew.
    """
    if match.standalone:
        ws = match.workspace_id
        return _has(user, ws, ADMIN, COACH) or (
            _has(user, ws, REFEREE) and (match.created_by == user.id or is_official(user, match)))
    return _staff_or_official(user, match)


def can_add_standalone_clip(user, workspace_id: int | None) -> bool:
    """A clip without a match: referees (as its author), coaches and admins."""
    return can_create_match(user, workspace_id) and can_view(user)


def _staff_or_author(user, clip) -> bool:
    ws = clip.match.workspace_id
    return _has(user, ws, ADMIN, COACH) or (_has(user, ws, REFEREE) and clip.author_id == user.id)


def can_edit_standalone_clip(user, clip) -> bool:
    """League, function and referee of a clip without a match: staff, or the referee who added it."""
    return can_view(user) and _staff_or_author(user, clip)


def can_describe_clip(user, clip) -> bool:
    return can_manage_clips(user, clip.match)


def can_tag_clip(user, clip) -> bool:
    """Coaches and admins tag any clip; a referee only the clips they marked. Tags are saved with the description
    form, so the route still needs `can_describe_clip`.
    """
    return can_view(user) and _staff_or_author(user, clip)


def can_delete_clip(user, clip, *, rows_free: bool = False) -> bool:
    """`rows_free`: the caller already knows that `sharing.may_delete` allows it."""
    return _is_admin(user) or (_has(user, clip.match.workspace_id, COACH, REFEREE) and clip.author_id == user.id
                               and (rows_free or sharing.may_delete(user, clip)))


def can_share_clip(user, clip) -> bool:
    return can_view(user) and _staff_or_author(user, clip)


def can_share_video(user, video) -> bool:
    """A whole recording is shared by staff, or by a referee of the match: its crew or the one who added it."""
    match = video.match
    ws = match.workspace_id
    return can_view(user) and (_has(user, ws, ADMIN, COACH) or (
        _has(user, ws, REFEREE) and (match.created_by == user.id or is_official(user, match))))


def _workspaces_of_share(link) -> set[int]:
    """Empty once every clip of the link is gone."""
    if link.video is not None:
        return {link.video.match.workspace_id}
    return {item.clip.match.workspace_id for item in link.items}


def can_revoke_share(user, link) -> bool:
    """Its creator, and whoever manages the members of the workspace whose content it shows."""
    if not can_view(user):
        return False
    if _is_admin(user) or link.created_by == user.id:
        return True
    found = _workspaces_of_share(link)
    return bool(found) and all(_has(user, workspace_id, COACH) for workspace_id in found)


def can_rate(user, workspace_id: int) -> bool:
    """Coach role only (the admin role alone is not enough), in the workspace the rating is made in."""
    return _has(user, workspace_id, COACH)


def can_edit_rating(user, rating) -> bool:
    return _is_admin(user) or (_has(user, rating.workspace_id, COACH) and rating.coach_id == user.id)


def can_delete_rating(user, rating) -> bool:
    return can_edit_rating(user, rating)


def can_create_sheet(user, workspace_id: int) -> bool:
    """Coach role only (the admin role alone is not enough, as with ratings), in the workspace the sheet is made in.
    One sheet per (match, coach, workspace) is enforced by the database; opening it again edits the existing
    one.
    """
    return _has(user, workspace_id, COACH)


def can_edit_sheet(user, sheet) -> bool:
    return can_view(user) and sheet.coach_id == user.id


def can_publish_sheet(user, sheet) -> bool:
    return can_edit_sheet(user, sheet)


def can_delete_sheet(user, sheet) -> bool:
    return can_view(user) and (_is_admin(user) or (sheet.coach_id == user.id and sheet.status == "draft"))


def can_view_sheet(user, sheet) -> bool:
    """Everybody else (including a referee outside the crew) must not learn it exists."""
    if not can_view(user):
        return False
    if sheet.coach_id == user.id:
        return True
    return sheet.status == "published" and (
        _has(user, sheet.workspace_id, ADMIN, COACH) or is_official(user, sheet.match))


def can_see_self_assessments(user, workspace_id: int | None) -> bool:
    """Whether the self-assessment list is offered: referees (their own sheets), coaches and admins."""
    return can_view(user) and _has(user, workspace_id, ADMIN, COACH, REFEREE)


def can_view_submitted_self_assessments(user, workspace_id: int | None) -> bool:
    """Coaches and admins read every submitted self-assessment; the list page and the match card use this."""
    return can_view(user) and _has(user, workspace_id, ADMIN, COACH)


def can_fill_self_assessment(user, match, workspace_id: int) -> bool:
    """Only a referee of the match's crew (an account-linked slot) starts a self-assessment of that match."""
    return can_view(user) and _has(user, workspace_id, REFEREE) and is_official(user, match)


def can_create_standalone_self_assessment(user, workspace_id: int | None) -> bool:
    """A referee may describe a match that is not in the system; coaches and admins only with the role too."""
    return can_view(user) and _has(user, workspace_id, REFEREE)


def can_edit_self_assessment(user, sa) -> bool:
    """The author, and only while it is a draft. Submitting needs the same right."""
    return can_view(user) and sa.user_id == user.id and sa.status == "draft"


def can_delete_self_assessment(user, sa) -> bool:
    return can_edit_self_assessment(user, sa)


def can_view_self_assessment(user, sa) -> bool:
    """The author always; coaches and admins only after submission. Everybody else, other crew members
    included, must not learn that it exists, so a denied view is answered with 404.
    """
    if not can_view(user):
        return False
    if sa.user_id == user.id:
        return True
    return sa.status == "submitted" and can_view_submitted_self_assessments(user, sa.workspace_id)


def can_reopen_self_assessment(user, sa) -> bool:
    """Admin only: returns a submitted sheet to draft so the author can edit it again."""
    return can_view(user) and _is_admin(user) and sa.status == "submitted"


def can_view_notification(user, notification) -> bool:
    """Somebody else's notification is answered with 404, so its existence is not revealed."""
    if not (can_view(user) and notification.recipient_id == user.id):
        return False
    return notification.workspace is None or can_view_members(user, notification.workspace)


def is_group_coach(user, group) -> bool:
    return user is not None and any(m.user_id == user.id and m.role == "coach" for m in group.members)


def can_create_group(user, workspace_id: int | None) -> bool:
    return can_view(user) and _has(user, workspace_id, ADMIN, COACH)


def can_see_my_groups(user) -> bool:
    return can_view(user)


def can_view_group(user, group) -> bool:
    """Everybody else gets 404, so a group's referee list is not revealed to a coach who does not lead it.
    Leading a group ends with the coach role in its workspace and comes back with it.
    """
    return can_view(user) and (_is_admin(user) or (
        is_group_coach(user, group) and _has(user, group.workspace_id, COACH)))


def can_manage_group(user, group) -> bool:
    return can_view_group(user, group)


def can_view_referee_profile(user) -> bool:
    """Everything on the profile is already open to every logged-in user; see `app/referee_profile.py`."""
    return can_view(user)


def has_own_referee_profile(user, workspace_id: int | None) -> bool:
    return can_view(user) and _has(user, workspace_id, REFEREE)


def can_create_set(user, workspace_id: int | None) -> bool:
    return can_view(user) and _has(user, workspace_id, ADMIN, COACH)


def can_edit_set(user, training_set) -> bool:
    """Every coach of the set's workspace and every admin may edit it, whoever created it."""
    return can_create_set(user, training_set.workspace_id)


def can_add_clip_to_set(user, clip, workspace_id: int | None = None) -> bool:
    """A clip goes into a set of its own workspace, a new one included; a shared one also into the sets of the
    workspace it is viewed in.
    """
    return can_create_set(user, clip.match.workspace_id if workspace_id is None else workspace_id)
