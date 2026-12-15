import logging
import os
import smtplib
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from sqlalchemy.orm import load_only
from app.models import db, Region, WeatherObservation, Alert
from app.services.risk_engine import calculate_region_risk
from app.collectors.inmet import get_region_station_summary
from app.text_format import br

logger = logging.getLogger(__name__)

# Limiares configuráveis via .env (com padrões seguros para o MVP)
RAIN_ALERT_MM = float(os.getenv("ALERT_RAIN_THRESHOLD_MM", "25.0"))       # Acumulado 24h >= 25mm
WIND_ALERT_KMH = float(os.getenv("ALERT_WIND_THRESHOLD_KMH", "55.0"))     # Vento >= 55 km/h
RISK_ALERT_SCORE = float(os.getenv("ALERT_RISK_THRESHOLD_SCORE", "50.0")) # Score >= 50 (Alto / Muito alto)
# Mesma regra na mesma região não dispara de novo antes deste intervalo (evento longo é
# relembrado no máximo a cada N horas). Substitui a deduplicação por dia UTC, que virava
# às 21h de Brasília e repetia o alerta 15 min depois.
ALERT_REPEAT_HOURS = float(os.getenv("ALERT_REPEAT_HOURS", "12"))


def send_email_notification(subject: str, body: str) -> str:
    """
    Envia notificação por e-mail se SMTP_HOST e ALERT_EMAIL_TO estiverem no .env;
    caso contrário, registra o disparo em log/painel e marca como 'registrado_painel'.
    """
    smtp_host = os.getenv("SMTP_HOST", "").strip()
    email_to = os.getenv("ALERT_EMAIL_TO", "").strip()

    if not smtp_host or not email_to:
        logger.info("[ALERTA PAINEL] %s — %s", subject, body)
        return "registrado_painel"

    try:
        smtp_port = int(os.getenv("SMTP_PORT", "587"))
        smtp_user = os.getenv("SMTP_USER", "")
        smtp_pass = os.getenv("SMTP_PASS", "")

        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = smtp_user or "alertas@climae-rs.local"
        msg["To"] = email_to
        msg.set_content(body)

        with smtplib.SMTP(smtp_host, smtp_port, timeout=10) as server:
            server.starttls()
            if smtp_user and smtp_pass:
                server.login(smtp_user, smtp_pass)
            server.send_message(msg)
        return "enviado_email"
    except Exception as exc:
        logger.error("Falha ao enviar e-mail de alerta: %s", exc)
        return "erro_envio"


def _sum_rain_by_hour(observations: list[WeatherObservation], cutoff: datetime) -> float:
    """
    Soma a chuva contando cada hora uma única vez (o maior valor da hora). A coleta grava
    várias estimativas do "agora" na mesma hora e cada uma já traz a chuva da hora inteira.
    A hora cortada pelo início da janela fica de fora, para não somar 13 horas em vez de 12.
    """
    cutoff = cutoff.replace(tzinfo=None)
    rain_by_hour: dict[datetime, float] = {}
    for obs in observations:
        hour = obs.observed_at.replace(minute=0, second=0, microsecond=0, tzinfo=None)
        if hour >= cutoff:
            rain_by_hour[hour] = max(rain_by_hour.get(hour, 0.0), obs.precipitation_mm or 0.0)
    return sum(rain_by_hour.values())


def evaluate_region_alerts(region: Region) -> list[Alert]:
    """
    Avalia regras de chuva intensa, vendaval e risco elevado para uma região
    (incluindo as últimas 12h recuperadas caso o servidor estivesse desligado),
    sem repetir a mesma regra na mesma região dentro de ALERT_REPEAT_HOURS.
    """
    now_utc = datetime.now(timezone.utc)
    current_hour_floor = now_utc.replace(minute=0, second=0, microsecond=0)
    past_12h_cutoff = now_utc - timedelta(hours=12)
    repeat_cutoff = (now_utc - timedelta(hours=ALERT_REPEAT_HOURS)).replace(tzinfo=None)

    # 1. Previsões futuras (próximas 24h)
    forecasts = (
        WeatherObservation.query
        .options(load_only(WeatherObservation.observed_at, WeatherObservation.precipitation_mm, WeatherObservation.wind_speed))
        .filter(
            WeatherObservation.region_id == region.id,
            WeatherObservation.is_forecast == True,
            WeatherObservation.observed_at >= current_hour_floor,
        )
        .order_by(WeatherObservation.observed_at.asc())
        .limit(24)
        .all()
    )

    # 2. Estimativas do modelo para as últimas 12h (não são medições de estação; inclui
    #    horas recuperadas pós-desligamento)
    recent_observed = (
        WeatherObservation.query
        .options(load_only(WeatherObservation.observed_at, WeatherObservation.precipitation_mm, WeatherObservation.wind_speed))
        .filter(
            WeatherObservation.region_id == region.id,
            WeatherObservation.is_forecast == False,
            WeatherObservation.observed_at >= past_12h_cutoff,
        )
        .order_by(WeatherObservation.observed_at.desc())
        .all()
    )

    rain_forecast_24h = sum((f.precipitation_mm or 0.0) for f in forecasts)
    rain_past_12h = _sum_rain_by_hour(recent_observed, past_12h_cutoff)

    peak_wind_forecast = max([f.wind_speed or 0.0 for f in forecasts], default=0.0)
    peak_wind_observed = max([o.wind_speed or 0.0 for o in recent_observed], default=0.0)

    # 3. Estação INMET no raio com ao menos 9 das últimas 12h: a medição substitui a
    #    estimativa do modelo para o passado (a previsão continua vindo dos modelos).
    past_rain_label = "estimada pelo modelo nas últimas 12 h"
    past_wind_label = "estimado pelo modelo nas últimas 12 h"
    station = get_region_station_summary(region, now=now_utc)
    if station:
        # Só o código: triggered_rule é String(100).
        station_ref = f"na estação INMET {station['code']}"
        if station["rain_12h_mm"] is not None:
            rain_past_12h = station["rain_12h_mm"]
            past_rain_label = f"medida {station_ref} nas últimas 12 h"
        if station["peak_wind_12h_kmh"] is not None:
            peak_wind_observed = station["peak_wind_12h_kmh"]
            past_wind_label = f"medido {station_ref} nas últimas 12 h"

    effective_rain = max(rain_forecast_24h, rain_past_12h)
    peak_wind = max(peak_wind_forecast, peak_wind_observed)

    risk_assessment = calculate_region_risk(region)

    triggered_rules = []

    if effective_rain >= RAIN_ALERT_MM:
        origem_chuva = "prevista em 24 h" if rain_forecast_24h >= rain_past_12h else past_rain_label
        triggered_rules.append((
            "CHUVA_INTENSA_24H",
            f"Chuva acumulada {origem_chuva}: {br(effective_rain)} mm (limite: {br(RAIN_ALERT_MM, None)} mm)"
        ))

    if peak_wind >= WIND_ALERT_KMH:
        origem_vento = "previsto" if peak_wind_forecast >= peak_wind_observed else past_wind_label
        triggered_rules.append((
            "VENDAVAL_PREVISTO",
            f"Vento {origem_vento}: {br(peak_wind)} km/h (limite: {br(WIND_ALERT_KMH, None)} km/h)"
        ))

    if risk_assessment.score is not None and risk_assessment.score >= RISK_ALERT_SCORE:
        triggered_rules.append((
            "RISCO_ELEVADO",
            f"Índice de risco no nível {risk_assessment.risk_level.lower()}: {br(risk_assessment.score)} de 100 pontos"
        ))

    created_alerts = []
    for rule_code, rule_desc in triggered_rules:
        # Prefixo comum ao formato novo e ao antigo (reg{id}_{regra}_{AAAA-MM-DD}).
        key_prefix = f"reg{region.id}_{rule_code}_"
        recent = (
            Alert.query
            .filter(
                Alert.region_id == region.id,
                Alert.dedup_key.startswith(key_prefix, autoescape=True),
                Alert.created_at >= repeat_cutoff,
            )
            .first()
        )
        if recent:
            continue
        dedup_key = f"{key_prefix}{now_utc:%Y%m%dT%H%M%S}"

        subject = f"[CLIMAE Alerta] {region.municipality} ({region.name}) — {rule_code}"
        status = send_email_notification(subject, rule_desc)
        channel = "email + painel" if status == "enviado_email" else "painel / log"

        new_alert = Alert(
            region_id=region.id,
            triggered_rule=rule_desc,
            created_at=now_utc,
            channel=channel,
            status=status,
            dedup_key=dedup_key,
        )
        db.session.add(new_alert)
        created_alerts.append(new_alert)

    if created_alerts:
        db.session.commit()

    return created_alerts


def evaluate_alerts_all_regions() -> int:
    regions = Region.query.all()
    total = 0
    for r in regions:
        total += len(evaluate_region_alerts(r))
    return total

# Aliases oficiais do serviço de alertas periódicos
evaluate_and_record_alerts = evaluate_alerts_all_regions
run_alert_engine = evaluate_alerts_all_regions
