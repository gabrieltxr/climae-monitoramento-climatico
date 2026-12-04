"""
Ciclo de coleta e manutenção diária, usados pelo agendador local (app/scheduler.py) e pelas
rotas /api/cron/* (hospedagem sem processo permanente, ex.: Vercel).
"""
import logging
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy.exc import IntegrityError

from app.collectors.inmet import collect_inmet_stations
from app.collectors.inmet_avisos import sync_official_warnings
from app.collectors.inmet_previsao import sync_official_forecasts
from app.collectors.open_meteo import collect_all_regions
from app.collectors.traffic_collector import update_highway_conditions
from app.models import db, JobRun
from app.services.alert_engine import run_alert_engine
from app.services.monthly_consolidation import consolidate_closed_month
from app.services.pruning_service import prune_expired_data

logger = logging.getLogger(__name__)

# Igual ao maxDuration do vercel.json: passado esse tempo, a execução anterior já acabou.
JOB_MIN_INTERVAL = timedelta(seconds=300)


def claim_job(name: str, now: datetime | None = None) -> bool:
    """
    Reserva a execução da tarefa; False se outra começou há menos de JOB_MIN_INTERVAL.
    O agendamento externo pode entregar a mesma chamada duas vezes ou várias em seguida, e
    duas coletas simultâneas gravariam linhas repetidas.
    """
    now = now or datetime.now(timezone.utc)
    claimed = (
        JobRun.query
        .filter(JobRun.name == name, JobRun.started_at <= now - JOB_MIN_INTERVAL)
        .update({"started_at": now}, synchronize_session=False)
    )
    db.session.commit()
    if claimed:
        return True
    if db.session.query(JobRun.name).filter_by(name=name).first():
        return False
    try:
        db.session.add(JobRun(name=name, started_at=now))
        db.session.commit()
        return True
    except IntegrityError:  # outra chamada criou a linha primeiro
        db.session.rollback()
        return False


def _run_steps(steps) -> dict:
    """Executa os passos em ordem; a falha de um não impede os seguintes."""
    results, failed = {}, []
    for name, func in steps:
        started = time.monotonic()
        try:
            result = func()
            logger.info("[CICLO] %s concluído em %.1f s: %s", name, time.monotonic() - started, result)
        except Exception as exc:
            # Sem o rollback, a sessão fica inválida e derruba os próximos passos.
            db.session.rollback()
            logger.exception("[CICLO] Falha em %s", name)
            result = {"error": type(exc).__name__}
            failed.append(name)
        results[name] = result
    return {"ok": not failed, "failed": failed, "steps": results}


def run_collection_cycle(weather_budget_seconds: float | None = None) -> dict:
    """
    1. tempo (Open-Meteo); 2. corredores viários, a partir da previsão; 3. INMET, antes dos
    alertas para que eles usem o dado medido; 4. risco e alertas.
    """
    summary = _run_steps([
        ("weather", lambda: collect_all_regions(budget_seconds=weather_budget_seconds)),
        ("highways", update_highway_conditions),
        ("inmet_stations", collect_inmet_stations),
        ("inmet_warnings", sync_official_warnings),
        ("inmet_forecasts", sync_official_forecasts),
        ("alerts", run_alert_engine),
    ])
    weather = summary["steps"]["weather"]
    # Falha de rede não gera exceção no coletor: sem nenhuma região coletada, o ciclo falhou.
    if weather.get("total_regions") and not weather.get("success"):
        summary["ok"] = False
        summary["failed"].append("weather")
    return summary


def run_daily_maintenance() -> dict:
    """Purga de dados vencidos e consolidação do mês encerrado (idempotentes)."""
    summary = _run_steps([
        ("prune", prune_expired_data),
        ("monthly", consolidate_closed_month),
    ])
    # A purga captura os próprios erros e devolve status "failed".
    if summary["steps"]["prune"].get("status") == "failed":
        summary["ok"] = False
        summary["failed"].append("prune")
    return summary
