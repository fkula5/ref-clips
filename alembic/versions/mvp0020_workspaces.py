"""Workspaces, stage 1: the tables, workspace_id on the content tables and the default workspace "PZK" holding all
existing data and accounts."""
from alembic import op
import sqlalchemy as sa


revision = 'mvp0020'
down_revision = 'mvp0019'
branch_labels = None
depends_on = None


SCOPED_TABLES = ('matches', 'self_assessments', 'training_sets', 'training_groups', 'upload_sessions')


def upgrade() -> None:
    op.create_table(
        'workspaces',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(length=100), nullable=False),
        sa.Column('coordinator_id', sa.Integer(), nullable=True),
        sa.Column('archived_at', sa.DateTime(), nullable=True),
        sa.Column('created_at', sa.DateTime(), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
        sa.ForeignKeyConstraint(['coordinator_id'], ['users.id'],
                                name=op.f('fk_workspaces_coordinator_id_users'), ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_workspaces')),
        sa.UniqueConstraint('name', name=op.f('uq_workspaces_name')),
    )
    op.create_table(
        'workspace_members',
        sa.Column('workspace_id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(length=10), nullable=False),
        sa.Column('created_at', sa.DateTime(), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
        sa.CheckConstraint("status IN ('pending', 'active')", name=op.f('ck_workspace_members_status_valid')),
        sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'],
                                name=op.f('fk_workspace_members_workspace_id_workspaces'), ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'],
                                name=op.f('fk_workspace_members_user_id_users'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('workspace_id', 'user_id', name=op.f('pk_workspace_members')),
    )
    op.create_index(op.f('ix_workspace_members_user_id'), 'workspace_members', ['user_id'], unique=False)
    op.create_table(
        'workspace_member_roles',
        sa.Column('workspace_id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('role', sa.String(length=20), nullable=False),
        sa.CheckConstraint("role IN ('coach', 'referee')", name=op.f('ck_workspace_member_roles_role_valid')),
        sa.ForeignKeyConstraint(
            ['workspace_id', 'user_id'], ['workspace_members.workspace_id', 'workspace_members.user_id'],
            name=op.f('fk_workspace_member_roles_workspace_id_workspace_members'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('workspace_id', 'user_id', 'role', name=op.f('pk_workspace_member_roles')),
    )

    op.execute("INSERT INTO workspaces (id, name) VALUES (1, 'PZK')")
    op.execute("INSERT INTO workspace_members (workspace_id, user_id, status) SELECT 1, id, 'active' FROM users")
    op.execute("INSERT INTO workspace_member_roles (workspace_id, user_id, role) "
               "SELECT 1, user_id, role FROM user_roles WHERE role IN ('coach', 'referee')")

    for table in SCOPED_TABLES:
        with op.batch_alter_table(table) as batch:
            batch.add_column(sa.Column('workspace_id', sa.Integer(), server_default='1', nullable=False))
            batch.create_foreign_key(op.f(f'fk_{table}_workspace_id_workspaces'), 'workspaces',
                                     ['workspace_id'], ['id'])
    with op.batch_alter_table('sessions') as batch:
        batch.add_column(sa.Column('workspace_id', sa.Integer(), nullable=True))
        batch.create_foreign_key(op.f('fk_sessions_workspace_id_workspaces'), 'workspaces',
                                 ['workspace_id'], ['id'], ondelete='SET NULL')


def downgrade() -> None:
    for table in (*SCOPED_TABLES, 'sessions'):
        with op.batch_alter_table(table) as batch:
            batch.drop_constraint(op.f(f'fk_{table}_workspace_id_workspaces'), type_='foreignkey')
            batch.drop_column('workspace_id')
    op.drop_table('workspace_member_roles')
    op.drop_index(op.f('ix_workspace_members_user_id'), table_name='workspace_members')
    op.drop_table('workspace_members')
    op.drop_table('workspaces')
