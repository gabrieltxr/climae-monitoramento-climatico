"""Tabela rate_limit_hits: limites de relatos de energia por IP, compartilhados entre processos.

Revision ID: 0008_rate_limit_hits
Revises: 0007_job_runs
"""
from alembic import op
import sqlalchemy as sa


revision = '0008_rate_limit_hits'
down_revision = '0007_job_runs'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'rate_limit_hits',
        sa.Column('key', sa.String(length=64), nullable=False),
        sa.Column('slot', sa.Integer(), autoincrement=False, nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('key', 'slot'),
    )
    op.create_index('ix_rate_limit_hits_expires_at', 'rate_limit_hits', ['expires_at'])


def downgrade():
    op.drop_index('ix_rate_limit_hits_expires_at', table_name='rate_limit_hits')
    op.drop_table('rate_limit_hits')
