"""network lightning strikes kept, and the hours the strike feed was heard

Until now they were held for an hour in memory only.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-28
"""
from alembic import op
import sqlalchemy as sa


revision = '0007'
down_revision = '0006'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'area_strike',
        sa.Column('ts', sa.Float(), nullable=False),
        sa.Column('east', sa.Float(), nullable=False),
        sa.Column('north', sa.Float(), nullable=False),
        sa.PrimaryKeyConstraint('ts', 'east', 'north'),
        if_not_exists=True,
    )
    op.create_table(
        'strike_hour',
        sa.Column('hour_ts', sa.Integer(), autoincrement=False, nullable=False),
        sa.PrimaryKeyConstraint('hour_ts'),
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_table('strike_hour')
    op.drop_table('area_strike')
