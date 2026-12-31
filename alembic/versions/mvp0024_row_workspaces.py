"""Shared matches, stage 1: ratings, comments, sheets, self-assessments and notifications record the workspace they
were made in. So far that is always the workspace of what they belong to.

Additive (docs/ci-cd.md): the columns have a server default, the default organization, so that the previous image can
still insert after a rollback or during a deploy. The application refuses to rely on it (app/models.py). A row whose
clip or match is gone keeps the default.
"""
from alembic import op
import sqlalchemy as sa


revision = 'mvp0024'
down_revision = 'mvp0023'
branch_labels = None
depends_on = None

# table -> columns that, with workspace_id, are unique
UNIQUE = {'ratings': ['clip_id', 'coach_id'], 'sheets': ['match_id', 'coach_id'],
          'self_assessments': ['match_id', 'user_id']}


def _of_match(table: str) -> str:
    return f"(SELECT workspace_id FROM matches WHERE id = {table}.match_id)"


def _of_clip(table: str) -> str:
    return (f"(SELECT m.workspace_id FROM clips c JOIN matches m ON m.id = c.match_id "
            f"WHERE c.id = {table}.clip_id)")


def _column(name: str) -> sa.Column:
    return sa.Column(name, sa.Integer(), server_default='1', nullable=False)


def _fill(table: str, column: str, *sources: str) -> None:
    op.execute(f"UPDATE {table} SET {column} = COALESCE({', '.join(sources)}, {column})")


def upgrade() -> None:
    for table in ('ratings', 'comments', 'sheets'):
        op.add_column(table, _column('workspace_id'))
    op.add_column('notifications', _column('context_workspace_id'))

    _fill('ratings', 'workspace_id', _of_clip('ratings'))
    _fill('comments', 'workspace_id', _of_match('comments'), _of_clip('comments'))
    _fill('sheets', 'workspace_id', _of_match('sheets'))
    _fill('self_assessments', 'workspace_id', _of_match('self_assessments'))  # without a match it keeps its own
    _fill('notifications', 'context_workspace_id',
          _of_match('notifications'), _of_clip('notifications'),
          "(SELECT m.workspace_id FROM sheets s JOIN matches m ON m.id = s.match_id WHERE s.id = notifications.sheet_id)",
          "(SELECT workspace_id FROM self_assessments WHERE id = notifications.self_assessment_id)",
          "(SELECT workspace_id FROM training_groups WHERE id = notifications.group_id)",
          "workspace_id")

    for table in ('ratings', 'comments', 'sheets', 'self_assessments'):
        with op.batch_alter_table(table) as batch:
            if table != 'self_assessments':
                batch.create_foreign_key(op.f(f'fk_{table}_workspace_id_workspaces'), 'workspaces',
                                         ['workspace_id'], ['id'])
            if table in UNIQUE:
                name = op.f(f'uq_{table}_{UNIQUE[table][0]}')
                batch.drop_constraint(name, type_='unique')
                batch.create_unique_constraint(name, [*UNIQUE[table], 'workspace_id'])
    with op.batch_alter_table('notifications') as batch:
        batch.create_foreign_key(op.f('fk_notifications_context_workspace_id_workspaces'), 'workspaces',
                                 ['context_workspace_id'], ['id'], ondelete='CASCADE')


def downgrade() -> None:
    with op.batch_alter_table('notifications') as batch:
        batch.drop_constraint(op.f('fk_notifications_context_workspace_id_workspaces'), type_='foreignkey')
        batch.drop_column('context_workspace_id')
    for table in ('ratings', 'comments', 'sheets', 'self_assessments'):
        with op.batch_alter_table(table) as batch:
            if table in UNIQUE:
                name = op.f(f'uq_{table}_{UNIQUE[table][0]}')
                batch.drop_constraint(name, type_='unique')
                batch.create_unique_constraint(name, UNIQUE[table])
            if table != 'self_assessments':
                batch.drop_constraint(op.f(f'fk_{table}_workspace_id_workspaces'), type_='foreignkey')
                batch.drop_column('workspace_id')
