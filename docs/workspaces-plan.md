# Workspaces: implementation plan

Plan for the stories in [workspaces.md](workspaces.md). All seven stages are implemented.

## Design

### Data

| Change | Detail |
|---|---|
| `workspaces` | `id`, `name` (unique), `coordinator_id` → users, `archived_at`, `created_at` |
| `workspace_members` | `workspace_id`, `user_id`, `status` (`pending`, `active`), `created_at`; unique per pair |
| `workspace_member_roles` | `workspace_id`, `user_id`, `role` (`coach`, `referee`); both may be held, as today |
| `workspace_invites` | `workspace_id`, `token_hash`, `created_by`, `created_at`, `expires_at`, `revoked_at` |
| `workspace_registrations` | `invite_id`, `email`, `token_hash`, `created_at`, `expires_at`: accounts asked for and not confirmed yet |
| `workspace_id` column | on `matches`, `self_assessments`, `training_sets`, `training_groups`, `upload_sessions` |
| `sessions.workspace_id` | the workspace currently selected |

Videos, clips, comments, ratings, sheets and scoresheets inherit the workspace from their match. A clip without a match inherits it from its hidden carrier match. `upload_sessions` and `self_assessments` need their own column because `match_id` may be empty.

`admin` stays a global role in `user_roles`. `coach` and `referee` move to the membership. The coordinator has the rights of a managing coach plus appointing coaches.

The shared dictionaries (leagues, categories, tags, sheet elements) are managed by the global administrator only, because a change there reaches every workspace.

### Access rules

1. An object belongs to one workspace. Without an active membership there (and without `admin`) the answer is 404.
2. Roles are read from the object's workspace. Actions without an object (add a match, open a list) use the selected workspace.
3. Opening a link to an object in another of my workspaces opens it and selects that workspace.
4. An archived workspace refuses every write (see „Archiving” below).

Scoping is explicit: one module (`app/workspaces.py`) provides the membership check and the query filters, and `app/loaders.py` applies them. No implicit ORM-wide filter, because column queries and aggregates would slip past it unnoticed.

## Places that must be scoped

| Area | Where |
|---|---|
| Object lookups | `loaders.py`, plus direct `db.get` calls in routers: sheets, self-assessments, groups, ratings, comments, notifications, uploads, retention |
| Media and files | video stream and download, clip file and download, scoresheets, set clip download, ZIP export, self-assessment PDF and ZIP |
| Watch rooms | create, open, and the WebSocket permission check |
| Lists and filters | `match_list.py`, `clip_list.py`, filter options in `routers/frontend.py`, self-assessment list, sets, groups, review queue |
| People pickers | crew and referee options in `services.py`, group candidates, `routers/matches.py` |
| Aggregates | `referee_profile.py`, group activity, league and category usage counts |
| Cross-references | adding a clip to a set, pinning a set to a group, attaching a clip to a self-assessment: both sides must share a workspace |
| Background | `notify.py` recipients, `digest.py` queries, notification list and bell (hide items from workspaces the user left) |

Public share links (`/s/…`) keep working without login. Creating and listing them is scoped.

## Stages

Each stage is one pull request and leaves the application releasable. No interface for creating a second workspace existed before stage 5, so partial scoping could not leak.

| # | Stage | Done when |
|---|---|---|
| 1 | Schema and migration: new tables and columns, default workspace "PZK", every account and its roles copied into it. New accounts and role changes keep memberships in step. | Migration tested on a copy of real-shaped data; no visible change |
| 2 | Scope objects, files and watch rooms. Add the leak test (below). | Leak test passes for every route with an id |
| 3 | Scope lists, pickers, aggregates, cross-references, notifications and digest. New content without a parent gets the current workspace; content made from a parent keeps the parent's. A removed member's unfinished upload does not block them from starting a new one. | Two-workspace tests show nothing foreign |
| 4 | Permissions read roles from the membership; `coach` and `referee` leave `user_roles`. | Permission tests cover different roles in two workspaces |
| 5 | Interface: create workspace, assign coordinator, members, coaches, switcher. The one account is moved out of "PZK" by an administrator in the app, after the release. | End-to-end test of stories WS-01, 02, 05, 06, 07 (`tests/e2e/test_vue_workspaces.py`) |
| 6 | Invite links with approval and account creation (migration mvp0022). | Stories WS-03, 04, including expiry and revocation (`tests/test_invites.py`, `tests/e2e/test_vue_invites.py`) |
| 7 | Archiving and restoring (no migration: `archived_at` exists since stage 1). | Story WS-08; every write refused (`tests/test_workspace_archive.py`, `tests/e2e/test_vue_workspaces.py`) |

### Leak test

A test builds two workspaces with the same kinds of content, then calls every route as a member of the other one and expects 404. It takes the route list from the application, so a new route that is not covered fails the test.

### Archiving (stage 7)

`app/archive.py` holds the rule, in two layers:

- Every insert, update and delete the ORM makes is checked against the workspace of the row, including bulk statements. Each table is listed as workspace content or as not, and a test fails for a new table. SQL written by hand would not be seen.
- A state-changing request that names an object of an archived workspace is refused before the route runs.

Exempt requests are listed there with their reasons. A test takes every state-changing route from the application and fails for one that is neither refused nor listed. Files are removed only after the database has accepted the change.

Public share links survive archiving until revoked (or until their own expiry). Shared dictionaries stay editable: renaming a category or a tag also changes how archived content reads.

### Migration and release

- Back up the database before releasing stage 1 and stage 4.
- The migration puts **all** accounts into "PZK". The one account that does not belong there is moved by hand once stage 5 is released, not by code or a migration, so no e-mail address enters the repository. Until then it sees what it sees today.

### Invite links (stage 6)

- Only hashes of tokens are stored; every public endpoint and every mail is rate-limited (README, „Invite links”).
- The join page does not reveal whether an e-mail already has an account; the difference is only in the mail.
- No account exists before the address is confirmed.
- A pending member sees the workspace name and nothing else.
- The proxy and the application logs replace the token in `/join/…` and `/register/…`.

## Open questions

| Question | Proposal | Needed by |
|---|---|---|
| Does a removed member keep access to their own sheets and self-assessments? | No; the content stays in the workspace | stage 3 |
| Do public share links survive archiving? | Yes, until revoked | decided, stage 7 |
| Where does the one account outside "PZK" go? | — | the administrator's move after stage 5 |
| Name in the interface | „Organizacja” (used since stage 5) | decided |

This plan also assumes the unconfirmed points in [workspaces.md](workspaces.md).
