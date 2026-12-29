"""Workspaces, stage 4: coach and referee are roles of a workspace membership; user_roles keeps only admin."""
from alembic import op


revision = 'mvp0021'
down_revision = 'mvp0020'
branch_labels = None
depends_on = None


# Until now user_roles was the source of truth and was mirrored into workspace 1. An account that is also in another
# workspace keeps its memberships as they are: its user_roles cannot say which workspace a role belongs to.
ONLY_DEFAULT = "SELECT user_id FROM workspace_members GROUP BY user_id HAVING COUNT(*) = 1 AND MIN(workspace_id) = 1"


def upgrade() -> None:
    op.execute("INSERT INTO workspace_members (workspace_id, user_id, status) "
               "SELECT 1, id, 'active' FROM users WHERE id NOT IN (SELECT user_id FROM workspace_members)")
    op.execute(f"DELETE FROM workspace_member_roles WHERE user_id IN ({ONLY_DEFAULT}) AND NOT EXISTS "
               "(SELECT 1 FROM user_roles r WHERE r.user_id = workspace_member_roles.user_id "
               "AND r.role = workspace_member_roles.role)")
    op.execute("INSERT INTO workspace_member_roles (workspace_id, user_id, role) "
               "SELECT 1, user_id, role FROM user_roles r WHERE role IN ('coach', 'referee') "
               f"AND user_id IN ({ONLY_DEFAULT}) AND NOT EXISTS (SELECT 1 FROM workspace_member_roles m "
               "WHERE m.workspace_id = 1 AND m.user_id = r.user_id AND m.role = r.role)")
    op.execute("DELETE FROM user_roles WHERE role IN ('coach', 'referee')")


def downgrade() -> None:
    op.execute("INSERT INTO user_roles (user_id, role) "
               "SELECT DISTINCT r.user_id, r.role FROM workspace_member_roles r "
               "JOIN workspace_members m ON m.workspace_id = r.workspace_id AND m.user_id = r.user_id "
               "WHERE m.status = 'active' AND NOT EXISTS "
               "(SELECT 1 FROM user_roles u WHERE u.user_id = r.user_id AND u.role = r.role)")
