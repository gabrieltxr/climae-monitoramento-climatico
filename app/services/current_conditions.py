"""
Estimativa "atual" do modelo por região, com limite de idade.

A coleta grava a cada ciclo (30 min) uma estimativa do momento atual (is_forecast=False).
Se a coleta para (servidor desligado, API fora), a última estimativa gravada envelhece e
não pode mais ser tratada como "agora": o risco viraria "Baixo" com dados de dias atrás.
"""
import os
from datetime import datetime, timedelta, timezone

from app.models import WeatherObservation

# Ciclo de 30 min + até 15 min de atraso do agendamento do Vercel + até 15 min entre o horário
# da estimativa e a coleta, com folga para uma coleta falhar.
CURRENT_OBS_MAX_AGE_MINUTES = int(os.getenv("CURRENT_OBS_MAX_AGE_MINUTES", "90"))


def _aware(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


def is_recent_time(dt: datetime | None, now: datetime | None = None) -> bool:
    """True se o horário tem até CURRENT_OBS_MAX_AGE_MINUTES."""
    if dt is None:
        return False
    now = now or datetime.now(timezone.utc)
    return now - _aware(dt) <= timedelta(minutes=CURRENT_OBS_MAX_AGE_MINUTES)


def is_recent(obs: WeatherObservation | None, now: datetime | None = None) -> bool:
    """True se a estimativa tem até CURRENT_OBS_MAX_AGE_MINUTES (pela hora a que se refere)."""
    return obs is not None and is_recent_time(obs.observed_at, now)


def latest_current_observation(region_id: int) -> WeatherObservation | None:
    """Última estimativa gravada da região, de qualquer idade."""
    return (
        WeatherObservation.query
        .filter_by(region_id=region_id, is_forecast=False)
        .order_by(WeatherObservation.observed_at.desc())
        .first()
    )


def recent_current_observation(region_id: int, now: datetime | None = None) -> WeatherObservation | None:
    """Última estimativa da região só se ainda for recente; senão None."""
    obs = latest_current_observation(region_id)
    return obs if is_recent(obs, now) else None
