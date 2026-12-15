from datetime import datetime, timezone
from sqlalchemy.orm import load_only
from app.models import db, Region, WeatherObservation, TrafficEvent
from app.text_format import br
from app.services.current_conditions import CURRENT_OBS_MAX_AGE_MINUTES, is_recent_time, recent_current_observation

# Condição ESTIMADA de 7 corredores da Zona Sul do RS a partir da previsão dos modelos
# (chuva e vento comparados com limiares de cada trecho). Não há dado real de trânsito:
# nada aqui vem da PRF, Ecosul, DNIT, DAER ou da travessia. Os textos falam do que a
# previsão indica, nunca do que está acontecendo na pista. Não entra no índice de risco.
SOURCE_LABEL = "Estimativa CLIMAE (previsão dos modelos)"
NO_ALERT_LABEL = "Sem alerta na previsão"
NO_DATA_LABEL = "Sem dado recente"

HIGHWAY_CORRIDORS = [
    {
        "highway": "BR-116 (Eixo Sul — Pelotas / São Lourenço / Jaguarão)",
        "municipalities": ["Pelotas", "São Lourenço do Sul", "Jaguarão"],
        "type": "federal",
        "rain_alert_24h": 30.0,
        "rain_critical_24h": 55.0,
        "wind_alert": 50.0,
        "wind_critical": 68.0,
        "feature_note": "pontes sobre Canal São Gonçalo e Arroio Pelotas",
    },
    {
        "highway": "BR-392 (Corredor Portuário & Serra dos Tapes — Rio Grande / Pelotas / Canguçu)",
        "municipalities": ["Rio Grande", "Pelotas", "Canguçu"],
        "type": "serra_porto",
        "rain_alert_24h": 25.0,
        "rain_critical_24h": 45.0,
        "wind_alert": 48.0,
        "wind_critical": 65.0,
        "feature_note": "curvas sinuosas na Serra dos Tapes e acesso ao Porto",
    },
    {
        "highway": "BR-471 (Trecho Taim / Fronteira — Rio Grande / Santa Vitória / Chuí)",
        "municipalities": ["Rio Grande", "Santa Vitória do Palmar", "Chuí"],
        "type": "planicie_taim",
        "rain_alert_24h": 28.0,
        "rain_critical_24h": 50.0,
        "wind_alert": 45.0,
        "wind_critical": 62.0,
        "feature_note": "vento cruzado em campo aberto e visibilidade no Taim",
    },
    {
        "highway": "BR-293 (Corredor da Campanha — Pelotas / Capão do Leão / Piratini)",
        "municipalities": ["Pelotas"],
        "type": "federal",
        "rain_alert_24h": 28.0,
        "rain_critical_24h": 50.0,
        "wind_alert": 50.0,
        "wind_critical": 65.0,
        "feature_note": "travessia sobre a bacia do Rio Piratini",
    },
    {
        "highway": "ERS-734 (Corredor Urbano-Litorâneo — Rio Grande ↔ Balneário Cassino)",
        "municipalities": ["Rio Grande"],
        "type": "estadual_urbana",
        "rain_alert_24h": 18.0,      # Cota baixa: alaga com acumulados menores
        "rain_critical_24h": 35.0,
        "wind_alert": 45.0,
        "wind_critical": 60.0,
        "feature_note": "drenagem de planície costeira (pórtico ao Cassino)",
    },
    {
        "highway": "ERS-265 (Eixo Interiorano — São Lourenço do Sul ↔ Canguçu ↔ Piratini)",
        "municipalities": ["São Lourenço do Sul", "Canguçu"],
        "type": "estadual_interior",
        "rain_alert_24h": 20.0,      # Trechos de serra/pontes baixas
        "rain_critical_24h": 40.0,
        "wind_alert": 45.0,
        "wind_critical": 60.0,
        "feature_note": "pontes baixas sobre arroios e declives de serra",
    },
    {
        "highway": "BR-101 / Travessia Hidroviária (Balsa Rio Grande ↔ São José do Norte)",
        "municipalities": ["Rio Grande", "São José do Norte"],
        "type": "hidroviario",
        "rain_alert_24h": 30.0,
        "rain_critical_24h": 55.0,
        "wind_alert": 35.0,          # Navegação no canal sente ventos a partir de 35 km/h
        "wind_critical": 48.0,       # Acima de 48 km/h há risco real de suspensão de balsa/lanchas
        "feature_note": "canal de acesso da Lagoa dos Patos (sensível a vento e nevoeiro)",
    },
]


def _get_corridor_weather_metrics(municipalities: list[str]) -> dict:
    """
    Reúne as métricas meteorológicas atuais e previstas (24h) de todos os municípios
    atravessados pelo corredor rodoviário/hidroviário. Estimativa "atual" velha (coleta
    parada) não entra; has_data=False quando nenhuma região tem estimativa recente nem previsão.
    """
    now_utc = datetime.now(timezone.utc)
    current_hour_floor = now_utc.replace(minute=0, second=0, microsecond=0)

    regions = Region.query.filter(Region.municipality.in_(municipalities)).all()
    if not regions:
        return {
            "max_cur_rain": 0.0,
            "max_rain_24h": 0.0,
            "max_cur_wind": 0.0,
            "max_wind_24h": 0.0,
            "max_humidity": 0.0,
            "critical_city": municipalities[0] if municipalities else "Zona Sul",
            "has_data": False,
        }

    max_cur_rain = 0.0
    max_rain_24h = 0.0
    max_cur_wind = 0.0
    max_wind_24h = 0.0
    max_humidity = 0.0
    critical_city = regions[0].municipality
    highest_stress = -1.0
    has_data = False

    for r in regions:
        cur = recent_current_observation(r.id, now_utc)
        fcs = (
            WeatherObservation.query
            .options(load_only(WeatherObservation.precipitation_mm, WeatherObservation.wind_speed))
            .filter(
                WeatherObservation.region_id == r.id,
                WeatherObservation.is_forecast == True,
                WeatherObservation.observed_at >= current_hour_floor,
            )
            .order_by(WeatherObservation.observed_at.asc())
            .limit(24)
            .all()
        )
        if not cur and not fcs:
            continue
        has_data = True

        c_rain = (cur.precipitation_mm or 0.0) if cur else 0.0
        c_wind = (cur.wind_speed or 0.0) if cur else 0.0
        c_hum = (cur.humidity_percent or 0.0) if cur else 0.0
        r_24h = sum((f.precipitation_mm or 0.0) for f in fcs)
        w_24h = max([f.wind_speed or 0.0 for f in fcs], default=0.0)

        max_cur_rain = max(max_cur_rain, c_rain)
        max_rain_24h = max(max_rain_24h, r_24h)
        max_cur_wind = max(max_cur_wind, c_wind)
        max_wind_24h = max(max_wind_24h, w_24h, c_wind)
        max_humidity = max(max_humidity, c_hum)

        stress = (c_rain * 4.0) + r_24h + (max(c_wind, w_24h) * 0.6)
        if stress > highest_stress:
            highest_stress = stress
            critical_city = r.municipality

    return {
        "max_cur_rain": round(max_cur_rain, 1),
        "max_rain_24h": round(max_rain_24h, 1),
        "max_cur_wind": round(max_cur_wind, 1),
        "max_wind_24h": round(max_wind_24h, 1),
        "max_humidity": round(max_humidity, 0),
        "critical_city": critical_city,
        "has_data": has_data,
    }


def _evaluate_corridor_status(corridor: dict, metrics: dict) -> tuple[str, str]:
    """
    Determina o status operacional e a descrição técnica do corredor
    com base no tipo de via (Federal, Serra, Estadual Urbana/Interior ou Travessia Hidroviária).
    """
    if not metrics.get("has_data", True):
        return (
            NO_DATA_LABEL,
            f"Sem estimativa do modelo nos últimos {CURRENT_OBS_MAX_AGE_MINUTES} min nem previsão "
            "para os municípios do trecho (coleta parada?). Nada a avaliar."
        )

    c_type = corridor["type"]
    cur_rain = metrics["max_cur_rain"]
    rain_24h = metrics["max_rain_24h"]
    peak_wind = metrics["max_wind_24h"]
    cur_wind = metrics["max_cur_wind"]
    hum = metrics["max_humidity"]
    city = metrics["critical_city"]

    # 1. Lógica específica para a Travessia Hidroviária (Balsa Rio Grande <-> São José do Norte)
    if c_type == "hidroviario":
        if cur_wind >= corridor["wind_critical"] or peak_wind >= corridor["wind_critical"]:
            return (
                "Risco de suspensão (vento forte no canal)",
                f"Previsão de vento de até {br(peak_wind, 0)} km/h no canal de acesso ({city}). Com esse vento, balsas e lanchas costumam ser suspensas por segurança — confirme com o operador da travessia."
            )
        if hum >= 96 and cur_wind <= 18.0:
            return (
                "Atenção (visibilidade restrita por nevoeiro)",
                f"Umidade de {br(hum, 0)}% com vento fraco favorece nevoeiro no canal da Lagoa dos Patos. A travessia pode atrasar."
            )
        if peak_wind >= corridor["wind_alert"] or rain_24h >= corridor["rain_alert_24h"]:
            return (
                "Operação em atenção (marola e vento moderado)",
                f"Previsão de vento de {br(peak_wind, 0)} km/h e chuva de {br(rain_24h)} mm em 24 h: cautela no embarque entre Rio Grande e São José do Norte."
            )
        return (NO_ALERT_LABEL, f"Previsão sem vento nem chuva acima dos limiares da travessia (vento máximo de {br(peak_wind, 0)} km/h).")

    # 2. Lógica para Rodovias (Federais e Estaduais)
    # Condição Crítica (Bloqueio Parcial / Alerta Máximo)
    if cur_rain >= 8.0 or rain_24h >= corridor["rain_critical_24h"] or peak_wind >= corridor["wind_critical"]:
        if c_type == "estadual_urbana":
            return (
                "Alerta de alagamento na pista",
                f"Chuva forte estimada ({br(rain_24h)} mm em 24 h e {br(cur_rain)} mm na última hora) em {city}. Risco de lâmina d'água nas faixas laterais e rotatórias de acesso ao Cassino."
            )
        if c_type == "estadual_interior":
            return (
                "Risco crítico em pontes e trechos rurais",
                f"Previsão de {br(rain_24h)} mm em 24 h e vento de {br(peak_wind, 0)} km/h na altura de {city}. Risco de submersão de pontes baixas e barro na pista."
            )
        if c_type == "serra_porto":
            return (
                "Alerta severo na serra e no acesso portuário",
                f"Previsão de {br(rain_24h)} mm em 24 h e vento de {br(peak_wind, 0)} km/h ({city}). Risco de aquaplanagem, queda de galhos e lentidão na Serra dos Tapes."
            )
        return (
            "Condição crítica (chuva ou vento severo)",
            f"Previsão de {br(rain_24h)} mm em 24 h e vento de até {br(peak_wind, 0)} km/h no trecho de {city} ({corridor['feature_note']}). Reduza a velocidade."
        )

    # Condição de Atenção (Pista Molhada / Vento Lateral / Neblina)
    if cur_rain >= 0.4 or rain_24h >= corridor["rain_alert_24h"] or peak_wind >= corridor["wind_alert"]:
        reasons = []
        if cur_rain >= 0.4:
            reasons.append(f"chuva estimada de {br(cur_rain)} mm na última hora")
        elif rain_24h >= corridor["rain_alert_24h"]:
            reasons.append(f"chuva prevista de {br(rain_24h)} mm em 24 h")
        if peak_wind >= corridor["wind_alert"]:
            reasons.append(f"vento previsto de {br(peak_wind, 0)} km/h")

        reason_str = " e ".join(reasons)
        return (
            "Atenção na pista",
            f"Trecho próximo a {city} com {reason_str}. Atenção redobrada em: {corridor['feature_note']}."
        )

    # Condição de Neblina densa em rodovias de várzea/planície (BR-471 Taim / BR-116)
    if hum >= 96 and cur_wind <= 15.0:
        return (
            "Atenção (visibilidade reduzida por neblina)",
            f"Umidade de {br(hum, 0)}% com vento fraco favorece neblina no trecho de {city} ({corridor['feature_note']}). Mantenha farol baixo aceso."
        )

    return (
        NO_ALERT_LABEL,
        f"Previsão sem chuva nem vento acima dos limiares do trecho (vento máximo de {br(peak_wind, 0)} km/h e chuva de {br(rain_24h)} mm em 24 h)."
    )


def update_highway_conditions() -> dict:
    """
    Recalcula a condição estimada dos 7 corredores a partir da previsão já gravada.
    """
    now_utc = datetime.now(timezone.utc)
    updated_count = 0

    for corridor in HIGHWAY_CORRIDORS:
        metrics = _get_corridor_weather_metrics(corridor["municipalities"])
        status_label, desc_text = _evaluate_corridor_status(corridor, metrics)
        source_label = SOURCE_LABEL

        existing = TrafficEvent.query.filter_by(highway=corridor["highway"]).first()
        if existing:
            existing.status = status_label
            existing.description = desc_text
            existing.source = source_label
            existing.reported_at = now_utc
        else:
            new_ev = TrafficEvent(
                highway=corridor["highway"],
                status=status_label,
                description=desc_text,
                source=source_label,
                reported_at=now_utc,
            )
            db.session.add(new_ev)

        updated_count += 1

    db.session.commit()
    return {"corridors_updated": updated_count, "timestamp": now_utc.isoformat()}


def get_traffic_panel_data() -> list[dict]:
    """
    Retorna a lista estruturada das ocorrências e condições dos 7 corredores rodoviários.
    Se o banco estiver vazio, aciona update_highway_conditions() para geração inicial.
    Os corredores só são recalculados no ciclo de coleta: com ela parada, a última avaliação
    gravada envelhece e sai como "Sem dado recente", não como se fosse de agora.
    """
    corridor_events = TrafficEvent.query.filter(TrafficEvent.highway.isnot(None)).order_by(TrafficEvent.id.asc()).all()
    if not corridor_events:
        update_highway_conditions()
        corridor_events = TrafficEvent.query.filter(TrafficEvent.highway.isnot(None)).order_by(TrafficEvent.id.asc()).all()

    stale_desc = (
        f"A última avaliação deste trecho tem mais de {CURRENT_OBS_MAX_AGE_MINUTES} min "
        "(coleta parada?). Nada a avaliar."
    )
    items = []
    for ev in corridor_events:
        recent = is_recent_time(ev.reported_at)
        items.append({
            "id": ev.id,
            "highway": ev.highway,
            "status": ev.status if recent else NO_DATA_LABEL,
            "description": ev.description if recent else stale_desc,
            "source": ev.source if recent else SOURCE_LABEL,
            "reported_at": (
                ev.reported_at.replace(tzinfo=timezone.utc).isoformat()
                if ev.reported_at and ev.reported_at.tzinfo is None
                else (ev.reported_at.isoformat() if ev.reported_at else None)
            ),
        })
    return items
