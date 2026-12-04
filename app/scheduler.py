import logging
import os
from datetime import datetime, timedelta, timezone
from apscheduler.schedulers.background import BackgroundScheduler
from app.services.collection_cycle import run_collection_cycle
from app.services.pruning_service import prune_expired_data
from app.services.monthly_consolidation import consolidate_closed_month
from app.models import WeatherObservation

logger = logging.getLogger(__name__)
scheduler = BackgroundScheduler()


def run_scheduled_cycle(app):
    """Executa o ciclo completo (tempo, corredores, INMET, risco e alertas)."""
    with app.app_context():
        print("[SCHEDULER] Executando ciclo de coleta...")
        summary = run_collection_cycle()
        if summary["ok"]:
            print("[SCHEDULER] Ciclo concluído com sucesso!")
        else:
            print(f"[SCHEDULER ERROR] Ciclo concluído com falha em: {', '.join(summary['failed'])}")


def init_scheduler(app):
    """
    Inicia o agendador em segundo plano a cada 30 minutos (padrão)
    e avalia alertas automaticamente após cada coleta.
    """
    if app.config.get("TESTING") or app.config.get("DISABLE_SCHEDULER") or os.environ.get("DISABLE_SCHEDULER") == "1":
        return

    if scheduler.running:
        return

    if os.environ.get("WERKZEUG_RUN_MAIN") == "true" or not app.debug:
        interval_minutes = int(os.getenv("COLLECT_INTERVAL_MINUTES", "30"))

        def scheduled_job():
            run_scheduled_cycle(app)

        def pruning_job():
            with app.app_context():
                logger.info("Executando rotina diária de purga de dados expirados...")
                prune_expired_data()

        def monthly_job():
            with app.app_context():
                logger.info("[SCHEDULER] Verificando consolidação do mês encerrado no histórico...")
                consolidate_closed_month()

        # Verifica ao ligar o servidor se o mês anterior já foi consolidado
        with app.app_context():
            try:
                consolidate_closed_month()
            except Exception as e:
                logger.warning("[SCHEDULER] Aviso na verificação de consolidação mensal: %s", e)

        # Verifica ao ligar o servidor se os dados têm mais de um ciclo; se sim, atualiza
        with app.app_context():
            try:
                last_obs = (
                    WeatherObservation.query
                    .filter_by(is_forecast=False)
                    .order_by(WeatherObservation.collected_at.desc())
                    .first()
                )
                now_utc = datetime.now(timezone.utc)
                should_collect = False
                if not last_obs or not last_obs.collected_at:
                    should_collect = True
                else:
                    col_time = last_obs.collected_at
                    if col_time.tzinfo is None:
                        col_time = col_time.replace(tzinfo=timezone.utc)
                    if (now_utc - col_time) > timedelta(minutes=interval_minutes):
                        should_collect = True

                if should_collect:
                    logger.info("Dados ausentes ou > %d min. Executando coleta inicial...", interval_minutes)
                    scheduled_job()
            except Exception:
                pass

        if not scheduler.running:
            scheduler.add_job(
                func=scheduled_job,
                trigger="interval",
                minutes=interval_minutes,
                id="open_meteo_collector",
                replace_existing=True,
            )
            scheduler.add_job(
                func=pruning_job,
                trigger="interval",
                hours=24,
                id="database_pruning_job",
                replace_existing=True,
            )
            # Verificação diária (e não só no dia 1º): o ERA5 do mês fechado só fica
            # completo ~5 dias depois; a checagem é idempotente e barata quando já consolidado.
            scheduler.add_job(
                func=monthly_job,
                trigger="cron",
                hour=3,
                minute=0,
                id="monthly_climate_consolidator",
                replace_existing=True,
            )
            scheduler.start()
            logger.info("APScheduler iniciado (coleta: %d min | purga: 24h | consolidação mensal: verificação diária às 03h).", interval_minutes)
