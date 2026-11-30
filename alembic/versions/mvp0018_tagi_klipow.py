"""Clip tags: a managed dictionary (tags) and the clip-to-tag association (clip_tags)."""
from alembic import op
import sqlalchemy as sa


revision = 'mvp0018'
down_revision = 'mvp0017'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'tags',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('code', sa.String(length=12), nullable=False),
        sa.Column('name', sa.String(length=100), nullable=False),
        sa.Column('description', sa.Text(), server_default='', nullable=False),
        sa.Column('position', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_tags')),
        sa.UniqueConstraint('code', name=op.f('uq_tags_code')),
    )
    op.create_table(
        'clip_tags',
        sa.Column('clip_id', sa.Integer(), nullable=False),
        sa.Column('tag_id', sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(['clip_id'], ['clips.id'], name=op.f('fk_clip_tags_clip_id_clips'), ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['tag_id'], ['tags.id'], name=op.f('fk_clip_tags_tag_id_tags'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('clip_id', 'tag_id', name=op.f('pk_clip_tags')),
    )
    op.create_index(op.f('ix_clip_tags_tag_id'), 'clip_tags', ['tag_id'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_clip_tags_tag_id'), table_name='clip_tags')
    op.drop_table('clip_tags')
    op.drop_table('tags')
