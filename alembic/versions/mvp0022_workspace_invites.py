"""Workspaces, stage 6: invite links, registrations awaiting e-mail confirmation and the join-request notification."""
from alembic import op
import sqlalchemy as sa


revision = 'mvp0022'
down_revision = 'mvp0021'
branch_labels = None
depends_on = None

OLD_KINDS = ("kind IN ('rating', 'rating_changed', 'clip_comment', 'match_comment', 'sheet_published', "
             "'group_added', 'self_assessment')")
NEW_KINDS = ("kind IN ('rating', 'rating_changed', 'clip_comment', 'match_comment', 'sheet_published', "
             "'group_added', 'self_assessment', 'join_request')")


def upgrade() -> None:
    op.create_table(
        'workspace_invites',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('workspace_id', sa.Integer(), nullable=False),
        sa.Column('token_hash', sa.String(length=64), nullable=False),
        sa.Column('created_by', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
        sa.Column('expires_at', sa.DateTime(), nullable=False),
        sa.Column('revoked_at', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'],
                                name=op.f('fk_workspace_invites_workspace_id_workspaces'), ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['created_by'], ['users.id'],
                                name=op.f('fk_workspace_invites_created_by_users'), ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_workspace_invites')),
        sa.UniqueConstraint('token_hash', name=op.f('uq_workspace_invites_token_hash')),
    )
    op.create_index(op.f('ix_workspace_invites_workspace_id'), 'workspace_invites', ['workspace_id'], unique=False)
    op.create_table(
        'workspace_registrations',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('invite_id', sa.Integer(), nullable=False),
        sa.Column('email', sa.String(length=255), nullable=False),
        sa.Column('token_hash', sa.String(length=64), nullable=False),
        sa.Column('created_at', sa.DateTime(), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
        sa.Column('expires_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['invite_id'], ['workspace_invites.id'],
                                name=op.f('fk_workspace_registrations_invite_id_workspace_invites'),
                                ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_workspace_registrations')),
        sa.UniqueConstraint('token_hash', name=op.f('uq_workspace_registrations_token_hash')),
    )
    for column in ('invite_id', 'email', 'expires_at'):
        op.create_index(op.f(f'ix_workspace_registrations_{column}'), 'workspace_registrations', [column], unique=False)

    with op.batch_alter_table('password_reset_requests') as batch:
        batch.add_column(sa.Column('invite_id', sa.Integer(), nullable=True))
    with op.batch_alter_table('notifications') as batch:
        batch.add_column(sa.Column('workspace_id', sa.Integer(), nullable=True))
        batch.drop_constraint(op.f('ck_notifications_kind_valid'), type_='check')
        batch.create_check_constraint(op.f('ck_notifications_kind_valid'), NEW_KINDS)
        batch.create_foreign_key(op.f('fk_notifications_workspace_id_workspaces'), 'workspaces',
                                 ['workspace_id'], ['id'], ondelete='CASCADE')
        batch.create_index(op.f('ix_notifications_workspace_id'), ['workspace_id'], unique=False)


def downgrade() -> None:
    op.execute("DELETE FROM notifications WHERE kind = 'join_request'")
    with op.batch_alter_table('notifications') as batch:
        batch.drop_index(op.f('ix_notifications_workspace_id'))
        batch.drop_constraint(op.f('fk_notifications_workspace_id_workspaces'), type_='foreignkey')
        batch.drop_constraint(op.f('ck_notifications_kind_valid'), type_='check')
        batch.create_check_constraint(op.f('ck_notifications_kind_valid'), OLD_KINDS)
        batch.drop_column('workspace_id')
    # The older code cannot show or decide a request, and its "add to the organization" would silently accept it.
    # Foreign keys are off while migrating, so the roles are deleted by hand.
    op.execute("DELETE FROM workspace_member_roles WHERE (workspace_id, user_id) IN "
               "(SELECT workspace_id, user_id FROM workspace_members WHERE status = 'pending')")
    op.execute("DELETE FROM workspace_members WHERE status = 'pending'")
    op.execute("DELETE FROM password_reset_requests WHERE kind IN ('join_view', 'join_mail', 'join', 'register')")
    with op.batch_alter_table('password_reset_requests') as batch:
        batch.drop_column('invite_id')
    op.drop_table('workspace_registrations')
    op.drop_table('workspace_invites')
