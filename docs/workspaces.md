# ref-clips: workspaces (planned, not implemented)

Today every active account sees almost all content, and training groups only organise views. A workspace (UI name still open, "organizacja" or "workspace") will be the first real access boundary. Example workspace names: "PZK", "RC 2026/27".

This document describes planned behaviour. Nothing here is implemented yet. The current behaviour is described in `user-stories.md`.

## Roles

| Role | Scope | Main rights |
|---|---|---|
| Administrator | Whole app | Creates and archives workspaces, appoints and changes the coordinator, sees all workspaces |
| Coordinator | One workspace | Main person in charge, e.g. the coordinator of the RC 2026/27 training path. Invites and removes people, appoints coaches as managers |
| Coach | One workspace | Appointed by the coordinator. Manages the workspace and adds people. Cannot delete or archive the workspace, cannot remove the coordinator or change the coordinator's role |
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

### WS-04 Join through an invite link
As an invited person, I join a workspace through the link, so that I can work in it.

- I either sign in to an existing account or create a new one. Today invites only activate accounts created by an admin; creating a new account through an invite is new.
- I join as a referee.
- I need approval by the coordinator or a coach before I see anything in the workspace.

### WS-05 Appoint and remove coaches
As a coordinator, I appoint coaches and take the role away, so that trusted people can help manage the workspace.

- A coach can manage the workspace and add people.
- A coach cannot delete or archive the workspace.
- A coach cannot remove the coordinator or change the coordinator's role.

### WS-06 See only the current workspace
As a member, I see only the resources of the current workspace, so that content of other workspaces stays out of my view.

- Lists and search show only the current workspace's resources.
- Notifications and e-mails cover every workspace I am a member of.
- A direct link to content of a workspace I am not a member of answers 404.

### WS-07 Switch between workspaces
As a member of several workspaces, I switch between them, so that I can work in each one.

- A member of one workspace does not see a switcher.
- A member of several workspaces can switch between them.

### WS-08 Archive a workspace
As an administrator, I archive a workspace, so that it stops being used without losing data.

- An archived workspace is read-only.
- Archiving deletes nothing.

## Migration

- One default workspace, "PZK", receives all existing data and all existing accounts.
- One account does not belong there. It is moved once members can be managed (see [workspaces-plan.md](workspaces-plan.md)); where it goes is not decided yet.
- The e-mail address of that account must not be stored in this repository.

## Proposed, not yet confirmed

- A match (with recordings, clips, comments, ratings, sheets and self-assessments) belongs to exactly one workspace.
- Training sets and training groups belong to a workspace. Groups remain a subdivision inside their workspace.
- Dictionaries (leagues, categories, tags, sheet elements) are shared by all workspaces.
- A new season is a new workspace. Referee history does not carry over.
- An account with no workspace can sign in and sees only a notice.

## Delivery order

1. Tables and migration into the default workspace "PZK", with no change in behaviour.
2. Filter every query and every media file by workspace, with tests that check for cross-workspace leaks.
3. Interface: workspace switcher, members, invites.

A second workspace must not be created before step 2 is done.
