"""weather_observations.weather_code: código WMO da estimativa atual.

A página principal escolhe a ilustração da condição do tempo (sol, nuvens, chuva...) por ele.
Linhas antigas ficam com NULL e a página mostra só o texto.

Revision ID: 0009_weather_code
Revises: 0008_rate_limit_hits
"""
from alembic import op
import sqlalchemy as sa


revision = '0009_weather_code'
down_revision = '0008_rate_limit_hits'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('weather_observations', schema=None) as batch_op:
        batch_op.add_column(sa.Column('weather_code', sa.SmallInteger(), nullable=True))


def downgrade():
    with op.batch_alter_table('weather_observations', schema=None) as batch_op:
        batch_op.drop_column('weather_code')
