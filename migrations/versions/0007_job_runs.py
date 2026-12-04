"""Tabela job_runs: início da última execução de cada tarefa chamada por HTTP.

Revision ID: 0007_job_runs
Revises: 0006_weather_source_120
"""
from alembic import op
import sqlalchemy as sa


revision = '0007_job_runs'
down_revision = '0006_weather_source_120'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'job_runs',
        sa.Column('name', sa.String(length=30), nullable=False),
        sa.Column('started_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('name'),
    )


def downgrade():
    op.drop_table('job_runs')
