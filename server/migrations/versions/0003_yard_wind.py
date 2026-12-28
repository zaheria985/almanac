"""yard wind: both feels-like values and the wind ratio in the nightly scorecard

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-17
"""
from alembic import op
import sqlalchemy as sa


revision = '0003'
down_revision = '0002'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('night_score') as batch:
        batch.add_column(sa.Column('feels_area', sa.Float(), nullable=True))
        batch.add_column(sa.Column('feels_yard', sa.Float(), nullable=True))
        batch.add_column(sa.Column('wind_ratio', sa.Float(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('night_score') as batch:
        batch.drop_column('wind_ratio')
        batch.drop_column('feels_yard')
        batch.drop_column('feels_area')
