"""
Tarefas periódicas chamadas por HTTP (schedules do vercel.json). Exigem
"Authorization: Bearer <CRON_SECRET>"; sem CRON_SECRET no ambiente, recusam tudo.
"""
import hmac
import os

from flask import Blueprint, jsonify, request

from app.services.collection_cycle import claim_job, run_collection_cycle, run_daily_maintenance

cron_bp = Blueprint("cron", __name__, url_prefix="/api/cron")

# Com a Open-Meteo lenta, para de coletar a tempo de rodar os demais passos dentro dos
# 300 s da função; as regiões que faltaram ficam para o próximo ciclo.
WEATHER_BUDGET_SECONDS = 120


@cron_bp.before_request
def require_cron_secret():
    secret = os.getenv("CRON_SECRET", "").strip()
    provided = request.headers.get("Authorization", "")
    if not secret or not hmac.compare_digest(provided.encode(), f"Bearer {secret}".encode()):
        return jsonify({"error": "Não autorizado."}), 401


def _run(name: str, func):
    if not claim_job(name):
        return jsonify({"ok": True, "skipped": "execução recente"})
    summary = func()
    return jsonify(summary), 200 if summary["ok"] else 500


@cron_bp.post("/collect")
def collect():
    return _run("collect", lambda: run_collection_cycle(WEATHER_BUDGET_SECONDS))


@cron_bp.post("/daily")
def daily():
    return _run("daily", run_daily_maintenance)
