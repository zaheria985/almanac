"""forecast step: forecast_fetch.kind and the nightly scorecard

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-17
"""
from alembic import op
import sqlalchemy as sa

from almanac.migrate import new_columns


revision = '0002'
down_revision = '0001'
branch_labels = None
depends_on = None


def upgrade() -> None:
    if new_columns(op.get_bind(), 'forecast_fetch', ('kind',)):
        with op.batch_alter_table('forecast_fetch') as batch:
            batch.add_column(sa.Column('kind', sa.String(length=16), server_default='hourly', nullable=False))
    op.create_index('ix_forecast_fetch_kind_ts', 'forecast_fetch', ['kind', 'ts'], unique=False, if_not_exists=True)
    op.create_table('night_score',
    sa.Column('evening', sa.String(length=10), nullable=False),
    sa.Column('window_start', sa.Integer(), nullable=False),
    sa.Column('window_end', sa.Integer(), nullable=False),
    sa.Column('predicted_ts', sa.Integer(), nullable=False),
    sa.Column('forecast_hours', sa.Integer(), nullable=False),
    sa.Column('area_low', sa.Float(), nullable=True),
    sa.Column('yard_low', sa.Float(), nullable=True),
    sa.Column('feels_pred', sa.Float(), nullable=True),
    sa.Column('offset', sa.Float(), nullable=True),
    sa.Column('calm_clear', sa.Integer(), nullable=False),
    sa.Column('evening_wind', sa.Float(), nullable=True),
    sa.Column('evening_sky', sa.Float(), nullable=True),
    sa.Column('evening_dewpoint', sa.Float(), nullable=True),
    sa.Column('evening_humidity', sa.Float(), nullable=True),
    sa.Column('actual_low', sa.Float(), nullable=True),
    sa.Column('actual_low_ts', sa.Integer(), nullable=True),
    sa.Column('actual_feels', sa.Float(), nullable=True),
    sa.Column('coverage', sa.Float(), nullable=True),
    sa.Column('scored_ts', sa.Integer(), nullable=True),
    sa.PrimaryKeyConstraint('evening'),
    if_not_exists=True
    )


def downgrade() -> None:
    op.drop_table('night_score')
    with op.batch_alter_table('forecast_fetch') as batch:
        batch.drop_index('ix_forecast_fetch_kind_ts')
        batch.drop_column('kind')
