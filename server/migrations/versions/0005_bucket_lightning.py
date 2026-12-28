"""tipping bucket (WH40) and lightning (WH57) columns in the 5-minute archive

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-17
"""
from alembic import op
import sqlalchemy as sa

from almanac.migrate import new_columns


revision = '0005'
down_revision = '0004'
branch_labels = None
depends_on = None

_COLUMNS = ('bucket_rain_rate', 'lightning_count', 'lightning_distance', 'bucket_rain')


def upgrade() -> None:
    with op.batch_alter_table('archive') as batch:
        for name in new_columns(op.get_bind(), 'archive', _COLUMNS):
            batch.add_column(sa.Column(name, sa.Float(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('archive') as batch:
        for name in reversed(_COLUMNS):
            batch.drop_column(name)
