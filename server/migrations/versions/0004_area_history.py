"""area history: NOAA daily summaries for nearby climate stations, its own layer

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-17
"""
from alembic import op
import sqlalchemy as sa


revision = '0004'
down_revision = '0003'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'area_daily',
        sa.Column('station', sa.String(length=16), nullable=False),
        sa.Column('day', sa.String(length=10), nullable=False),
        sa.Column('tmax', sa.Float(), nullable=True),
        sa.Column('tmin', sa.Float(), nullable=True),
        sa.Column('prcp', sa.Float(), nullable=True),
        sa.Column('snow', sa.Float(), nullable=True),
        sa.Column('flags', sa.Text(), server_default='{}', nullable=False),
        sa.Column('fetched_ts', sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint('station', 'day'),
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_table('area_daily')
