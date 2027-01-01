# ref-clips: workspaces

A workspace (UI name „Organizacja”) is the access boundary of the app. Example workspace names: "PZK", "RC 2026/27". Training groups stay a subdivision that only organises views.

| Story | State |
|---|---|
| WS-01 Create a workspace | Implemented |
| WS-02 Assign the coordinator | Implemented, together with adding and removing existing accounts |
| WS-03 Create an invite link | Implemented |
| WS-04 Join through an invite link | Implemented |
| WS-05 Appoint and remove coaches | Implemented |
| WS-06 See only the current workspace | Implemented |
| WS-07 Switch between workspaces | Implemented |
| WS-08 Archive a workspace | Implemented, with restoring |

The behaviour is described in detail in section 19 of `user-stories.md`.

## Roles

| Role | Scope | Main rights |
|---|---|---|
| Administrator | Whole app | Creates and archives workspaces, appoints and changes the coordinator, sees all workspaces |
| Coordinator | One workspace | Main person in charge, e.g. the coordinator of the RC 2026/27 training path. Removes people (invites them later), appoints coaches as managers, sets the referee role |
| Coach | One workspace | Appointed by the coordinator. Sets the referee role and removes members who are not coaches (adds people through invite links). Cannot appoint or remove coaches, cannot delete or archive the workspace, cannot remove the coordinator or change the coordinator's role |
| Referee | One workspace | Works with the workspace's resources as today |

## 1. Workspaces

### WS-01 Create a workspace
As an administrator, I create a workspace with a name, so that a group of people can work in its own space.

- The workspace has a name.
- A new workspace starts without a coordinator until one is assigned (WS-02).

### WS-02 Assign the coordinator
As an administrator, I assign the coordinator of a workspace, so that one person is in charge of it.

- Each workspace has one coordinator.
- The administrator can change the coordinator.

### WS-03 Create an invite link
As a coordinator or coach, I create an invite link to my workspace, so that many people can join with one link.

- One link serves many people.
- A link is valid for 7 days.
- A link can be revoked.
- It is revoked automatically when its author can no longer manage links in the workspace (removed, no longer coach or coordinator, account deactivated).

### WS-04 Join through an invite link
As an invited person, I join a workspace through the link, so that I can work in it.

- I either sign in to an existing account or create a new one, after confirming my e-mail address.
- I join as a referee.
- I need approval by the coordinator or a coach before I see anything in the workspace.

### WS-05 Appoint and remove coaches
As a coordinator, I appoint coaches and take the role away, so that trusted people can help manage the workspace.

- A coach can manage the workspace and add people (through invite links, WS-03).
- A coach cannot delete or archive the workspace.
- A coach cannot remove the coordinator or change the coordinator's role.
- Removing a person revokes their public share links to content of the workspace and their invite links there. The coordinator and coaches can revoke any public share link to the workspace's content.

### WS-06 See only the current workspace
As a member, I see only the resources of the current workspace, so that content of other workspaces stays out of my view.

- Lists and search show only the current workspace's resources.
- Notifications and e-mails cover every workspace I am a member of.
- A direct link to content of a workspace I am not a member of answers 404.
- An account without a membership gets no shared dictionary names and no job counts.

### WS-07 Switch between workspaces
As a member of several workspaces, I switch between them, so that I can work in each one.

- A member of one workspace does not see a switcher.
- A member of several workspaces can switch between them.

### WS-08 Archive a workspace
As an administrator, I archive a workspace, so that it stops being used without losing data.

- An archived workspace is read-only, for the administrator too. Only what takes access away (share and invite links, members, requests) or concerns one person stays possible.
- Archiving deletes nothing.
- Public share links keep working until revoked (by hand, or by removing their author).
- The administrator can restore it, so that a mistake is not permanent.

## Migration

- One default workspace, "PZK", receives all existing data and all existing accounts.
- One account does not belong there. An administrator moves it by hand on the workspace pages (add it where it goes, then remove it from "PZK"); where it goes is not decided yet.
- The e-mail address of that account must not be stored in this repository.

## Assumptions in the implementation

- A match (with recordings, clips, comments, ratings, sheets and self-assessments) belongs to exactly one workspace.
- Training sets and training groups belong to a workspace. Groups remain a subdivision inside their workspace.
- Dictionaries (leagues, categories, tags, sheet elements) are shared by all workspaces.
- The self-assessment sheet is switched on per workspace ([samoocena-sedziow.md](samoocena-sedziow.md)); a new one has it off.
- A new season is a new workspace. Referee history does not carry over.
- An account with no workspace can sign in and sees only a notice.

## Shared matches

Planned: a match is visible in every workspace one of its crew referees belongs to, while ratings, comments, assessment sheets and self-assessments stay separate per workspace.

Stage 1 (done, no visible change) records where each of those rows was made: `workspace_id` on ratings, comments, sheets and self-assessments, `context_workspace_id` on notifications (`notifications.workspace_id` still means the workspace of a join request). So far it is always the workspace of the match (or of the group). A rating, sheet or self-assessment is unique per workspace.

The migration is additive ([ci-cd.md](ci-cd.md)): in the database the columns default to the default organization, so an older image can still insert. The application must set them itself; an ORM insert without one fails.

Stage 2 (no visible change, no migration) reads those columns: a rating, comment, sheet or self-assessment is listed, counted, e-mailed and changed only where its own `workspace_id` is the one being viewed, for admins too, and it is archived with that workspace, not with its match.

- A match still shows in its own workspace only. `workspaces.viewing` and `notify._made_there` are the places that say so, and sharing changes them.
- A write to those four has to name the workspace the tab shows, in the `X-Workspace` header, and it must be the session's current one: otherwise 409. The selection is shared by all tabs, so a tab left behind would write into the wrong workspace. A missing header is refused the same way, which covers tabs opened before a deploy. Reads ignore the header.
- Rows written by an image from before stage 1 carry the default organization. There were none outside their match's workspace when stage 2 was made, so nothing was re-derived. After a rollback to such an image (v1.34 or older), re-derive the columns from the match (for notifications also from the group) before going forward again; until then those rows stay hidden.
- Deleting a match or clip still deletes the rows of every workspace; published or submitted sheets of any of them keep everybody but admins from deleting a match. Sharing has to settle this.
- Opening a notification selects the workspace of its target. With sharing it has to select `context_workspace_id`.

## Delivery order

1. Tables and migration into the default workspace "PZK", with no change in behaviour.
2. Filter every query and every media file by workspace, with tests that check for cross-workspace leaks.
3. Interface: workspace switcher and members, invites, archiving.
