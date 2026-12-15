"""
Estimativa "atual" do modelo por região, com limite de idade.

A coleta grava a cada ciclo (30 min) uma estimativa do momento atual (is_forecast=False).
Se a coleta para (servidor desligado, API fora), a última estimativa gravada envelhece e
não pode mais ser tratada como "agora": o risco viraria "Baixo" com dados de dias atrás.
"""
import math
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


def is_daytime(lat: float, lon: float, when: datetime) -> bool:
    """Sol acima do horizonte (aproximação da NOAA, erro de poucos minutos no nascer e no pôr)."""
    when = _aware(when).astimezone(timezone.utc)
    day_of_year = when.timetuple().tm_yday
    hours = when.hour + when.minute / 60
    g = 2 * math.pi / 365 * (day_of_year - 1 + (hours - 12) / 24)
    decl = (0.006918 - 0.399912 * math.cos(g) + 0.070257 * math.sin(g) - 0.006758 * math.cos(2 * g)
            + 0.000907 * math.sin(2 * g) - 0.002697 * math.cos(3 * g) + 0.00148 * math.sin(3 * g))
    eq_time = 229.18 * (0.000075 + 0.001868 * math.cos(g) - 0.032077 * math.sin(g)
                        - 0.014615 * math.cos(2 * g) - 0.040849 * math.sin(2 * g))
    solar_minutes = hours * 60 + eq_time + 4 * lon
    hour_angle = math.radians(solar_minutes / 4 - 180)
    phi = math.radians(lat)
    sin_elev = math.sin(phi) * math.sin(decl) + math.cos(phi) * math.cos(decl) * math.cos(hour_angle)
    return sin_elev > math.sin(math.radians(-0.833))  # refração + raio do disco solar
