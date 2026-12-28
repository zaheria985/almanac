"""the extra temperature channels, battery voltages and levels in the 5-minute archive

They were in every reading but not in the archive, so no page could show their history. The
time before is filled in when the app starts (almanac.archive.backfill).

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-28
"""
from alembic import op
import sqlalchemy as sa

from almanac.migrate import new_columns


revision = '0006'
down_revision = '0005'
branch_labels = None
depends_on = None

_COLUMNS = (
    'extra_temp1', 'extra_temp2', 'extra_temp3',
    'wh90_voltage', 'wh90_cap_voltage', 'wn38_voltage', 'bucket_voltage',
    'bucket_battery', 'lightning_battery',
)


def upgrade() -> None:
    with op.batch_alter_table('archive') as batch:
        for name in new_columns(op.get_bind(), 'archive', _COLUMNS):
            batch.add_column(sa.Column(name, sa.Float(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('archive') as batch:
        for name in reversed(_COLUMNS):
            batch.drop_column(name)
