"""Clips without a match: the hidden carrier match is flagged with matches.standalone."""
from alembic import op
import sqlalchemy as sa


revision = 'mvp0019'
down_revision = 'mvp0018'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('matches') as batch:
        batch.add_column(sa.Column('standalone', sa.Boolean(), server_default='0', nullable=False))


def downgrade() -> None:
    # Without the flag a carrier would turn into a bogus match, so those clips go with it (files are swept as orphans).
    op.execute('DELETE FROM matches WHERE standalone = 1')
    with op.batch_alter_table('matches') as batch:
        batch.drop_column('standalone')
