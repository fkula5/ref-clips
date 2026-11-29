"""Share links can point at a whole recording (share_links.video_id)."""
from alembic import op
import sqlalchemy as sa


revision = 'mvp0017'
down_revision = 'mvp0016'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('share_links', schema=None) as batch_op:
        batch_op.add_column(sa.Column('video_id', sa.Integer(), nullable=True))
        batch_op.create_foreign_key(batch_op.f('fk_share_links_video_id_videos'), 'videos', ['video_id'], ['id'],
                                    ondelete='CASCADE')
        batch_op.create_index(batch_op.f('ix_share_links_video_id'), ['video_id'], unique=False)


def downgrade() -> None:
    # Recording links have no clips, so without the column they would be empty dead links.
    op.execute('DELETE FROM share_links WHERE video_id IS NOT NULL')
    with op.batch_alter_table('share_links', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_share_links_video_id'))
        batch_op.drop_constraint(batch_op.f('fk_share_links_video_id_videos'), type_='foreignkey')
        batch_op.drop_column('video_id')
