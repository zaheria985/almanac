"""yard wind: both feels-like values and the wind ratio in the nightly scorecard

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-17
"""
from alembic import op
import sqlalchemy as sa

from almanac.migrate import new_columns


revision = '0003'
down_revision = '0002'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('night_score') as batch:
        for name in new_columns(op.get_bind(), 'night_score', ('feels_area', 'feels_yard', 'wind_ratio')):
            batch.add_column(sa.Column(name, sa.Float(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('night_score') as batch:
        batch.drop_column('wind_ratio')
        batch.drop_column('feels_yard')
        batch.drop_column('feels_area')
