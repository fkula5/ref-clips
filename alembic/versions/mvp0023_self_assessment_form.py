"""The self-assessment sheet belongs to chosen organizations: workspaces.self_assessment_form.

It is turned on for "RC 2026/27", and its members' sheets for matches outside the system move there. Sheets of
matches in the system stay with their match. The downgrade drops the column; moved sheets stay moved.
"""
from alembic import op
import sqlalchemy as sa


revision = 'mvp0023'
down_revision = 'mvp0022'
branch_labels = None
depends_on = None

TARGET = "SELECT id FROM workspaces WHERE name = 'RC 2026/27'"


def upgrade() -> None:
    op.add_column('workspaces', sa.Column('self_assessment_form', sa.Boolean(), server_default=sa.false(),
                                          nullable=False))
    op.execute("UPDATE workspaces SET self_assessment_form = 1 WHERE name = 'RC 2026/27'")
    op.execute(f"UPDATE self_assessments SET workspace_id = ({TARGET}) WHERE match_id IS NULL AND user_id IN "
               f"(SELECT user_id FROM workspace_members WHERE status = 'active' AND workspace_id = ({TARGET}))")


def downgrade() -> None:
    # Not a batch operation: that would drop and recreate the table every workspace row hangs on.
    op.drop_column('workspaces', 'self_assessment_form')
