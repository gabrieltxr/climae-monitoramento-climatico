"""weather_observations.source de 50 para 120 caracteres.

Os rótulos gravados pela coleta têm até 61 caracteres: o SQLite ignora o limite, o Postgres
recusa a gravação.

Revision ID: 0006_weather_source_120
Revises: 0005_daily_temp_means
"""
from alembic import op
import sqlalchemy as sa


revision = '0006_weather_source_120'
down_revision = '0005_daily_temp_means'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('weather_observations', schema=None) as batch_op:
        batch_op.alter_column('source', existing_type=sa.String(length=50), type_=sa.String(length=120),
                              existing_nullable=False)


def downgrade():
    with op.batch_alter_table('weather_observations', schema=None) as batch_op:
        batch_op.alter_column('source', existing_type=sa.String(length=120), type_=sa.String(length=50),
                              existing_nullable=False)
