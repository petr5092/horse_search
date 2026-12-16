"""Python MVP durable task, annotation revision and accepted export snapshots."""
from alembic import op
import sqlalchemy as sa

revision = '20261111_mvp'
down_revision = '20261108_gateway'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('mvp_tasks',
        sa.Column('id',sa.String(36),primary_key=True),
        sa.Column('project_id',sa.String(36),sa.ForeignKey('projects.id'),nullable=False),
        sa.Column('title',sa.String(255),nullable=False),
        sa.Column('assignee_id',sa.Integer(),sa.ForeignKey('users.id'),nullable=False),
        sa.Column('reviewer_id',sa.Integer(),sa.ForeignKey('users.id'),nullable=False),
        sa.Column('status',sa.String(20),nullable=False),
        sa.Column('lock_version',sa.Integer(),nullable=False),
        sa.Column('review_comment',sa.String(4000),nullable=False),
        sa.Column('export_bytes',sa.LargeBinary()))
    op.create_index('ix_mvp_tasks_project_id','mvp_tasks',['project_id'])
    op.create_table('mvp_items',
        sa.Column('id',sa.String(36),primary_key=True),
        sa.Column('task_id',sa.String(36),sa.ForeignKey('mvp_tasks.id'),nullable=False),
        sa.Column('name',sa.String(255),nullable=False),
        sa.Column('storage_backend',sa.String(16),nullable=False),
        sa.Column('image_key',sa.String(255),nullable=False),
        sa.Column('original_key',sa.String(255),nullable=False),
        sa.Column('image_sha256',sa.String(64),nullable=False),
        sa.Column('original_sha256',sa.String(64),nullable=False),
        sa.Column('width',sa.Integer(),nullable=False),
        sa.Column('height',sa.Integer(),nullable=False),
        sa.Column('revision',sa.Integer(),nullable=False),
        sa.Column('result',sa.String(16),nullable=False),
        sa.Column('boxes',sa.JSON(),nullable=False))
    op.create_index('ix_mvp_items_task_id','mvp_items',['task_id'])
    op.create_table('mvp_revisions',
        sa.Column('item_id',sa.String(36),sa.ForeignKey('mvp_items.id'),primary_key=True),
        sa.Column('revision',sa.Integer(),primary_key=True),
        sa.Column('actor_id',sa.Integer(),sa.ForeignKey('users.id'),nullable=False),
        sa.Column('created_at',sa.DateTime(timezone=True),nullable=False),
        sa.Column('result',sa.String(16),nullable=False),
        sa.Column('boxes',sa.JSON(),nullable=False))
    op.create_table('mvp_commands',
        sa.Column('id',sa.String(36),primary_key=True),
        sa.Column('task_id',sa.String(36),sa.ForeignKey('mvp_tasks.id'),nullable=False),
        sa.Column('actor_id',sa.Integer(),sa.ForeignKey('users.id'),nullable=False),
        sa.Column('request_id',sa.String(36),nullable=False),
        sa.Column('payload_hash',sa.String(64),nullable=False),
        sa.Column('response',sa.JSON(),nullable=False),
        sa.Column('created_at',sa.DateTime(timezone=True),nullable=False),
        sa.UniqueConstraint('task_id','actor_id','request_id'))


def downgrade():
    for table in ['mvp_commands','mvp_revisions','mvp_items','mvp_tasks']:
        op.drop_table(table)
