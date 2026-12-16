"""Project class snapshots, object name templates and ordered idempotent imports."""
from alembic import op
import sqlalchemy as sa

revision = '20261210_studio'
down_revision = '20261111_mvp'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('mvp_tasks') as batch:
        batch.add_column(sa.Column('label_schema', sa.JSON(), nullable=True))
        batch.add_column(sa.Column('object_name_template', sa.String(255), nullable=False, server_default='{class}-{index}'))
        batch.add_column(sa.Column('import_key', sa.String(64), nullable=True))
        batch.create_unique_constraint('uq_mvp_task_import', ['project_id', 'import_key'])
    with op.batch_alter_table('mvp_items') as batch:
        batch.add_column(sa.Column('position', sa.Integer(), nullable=False, server_default='0'))


def downgrade():
    with op.batch_alter_table('mvp_items') as batch:
        batch.drop_column('position')
    with op.batch_alter_table('mvp_tasks') as batch:
        batch.drop_constraint('uq_mvp_task_import', type_='unique')
        batch.drop_column('import_key')
        batch.drop_column('object_name_template')
        batch.drop_column('label_schema')
