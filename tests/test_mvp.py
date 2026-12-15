import os
import pytest
from datetime import datetime, timedelta, timezone
from app import create_app
from app.models import db, Region, WeatherObservation, Occurrence, Alert, TrafficEvent
from app.services.risk_engine import calculate_region_risk
from app.services.alert_engine import evaluate_region_alerts


# SQLite em memória por padrão; o CI roda a mesma suíte também no Postgres.
TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL", "sqlite:///:memory:")


class TestConfig:
    TESTING = True
    SQLALCHEMY_DATABASE_URI = TEST_DATABASE_URL
    SQLALCHEMY_TRACK_MODIFICATIONS = False


def frontend_source():
    """Página principal e seus scripts, num texto só."""
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    files = [root / "app" / "templates" / "index.html", *sorted((root / "public" / "static" / "js").glob("*.js"))]
    return "\n".join(f.read_text(encoding="utf-8") for f in files)


@pytest.fixture
def client():
    app = create_app(TestConfig)
    with app.app_context():
        db.create_all()
        reg = Region(
            municipality="Rio Grande",
            name="Centro / Zona Portuária",
            latitude=-32.0350,
            longitude=-52.0986,
        )
        db.session.add(reg)
        db.session.commit()
        yield app.test_client()
        db.session.remove()
        db.drop_all()


def test_health_and_regions(client):
    res_health = client.get("/api/health")
    assert res_health.status_code == 200
    assert res_health.get_json()["status"] == "ok"

    res_reg = client.get("/api/regions")
    assert res_reg.status_code == 200
    data = res_reg.get_json()
    assert len(data) == 1
    assert data[0]["municipality"] == "Rio Grande"


def test_risk_inconclusive_when_no_weather(client):
    """Se não houver dados meteorológicos, o risco deve ser marcado como Inconclusivo."""
    with client.application.app_context():
        reg = Region.query.first()
        assessment = calculate_region_risk(reg)
        assert assessment.score is None
        assert "Inconclusivo" in assessment.risk_level


def test_risk_and_alert_deduplication(client):
    """Valida cálculo de risco elevado e garante que o alerta não se repete na janela de 12h."""
    with client.application.app_context():
        reg = Region.query.first()
        now = datetime.now(timezone.utc)

        # Insere chuva intensa (40mm) e vento forte (65 km/h)
        obs = WeatherObservation(
            region_id=reg.id,
            observed_at=now,
            is_forecast=True,
            precipitation_mm=40.0,
            rain_probability=95.0,
            wind_speed=65.0,
            source="Open-Meteo",
        )
        occ = Occurrence(
            region_id=reg.id,
            event_type="Inundação",
            occurred_at=now,
            severity="Alta",
            source="Defesa Civil",
            reliability="confirmado",
        )
        db.session.add_all([obs, occ])
        db.session.commit()

        # 1ª execução: deve criar alertas
        first_run = evaluate_region_alerts(reg)
        assert len(first_run) >= 2

        # 2ª execução logo em seguida: deve retornar 0 novos alertas (deduplicação funcionando)
        second_run = evaluate_region_alerts(reg)
        assert len(second_run) == 0
        assert Alert.query.count() == len(first_run)


def test_corridor_condition_does_not_change_risk(client):
    """A condição dos corredores é estimada da mesma previsão: não pode somar de novo no risco."""
    from app.services.risk_engine import METHOD_VERSION
    with client.application.app_context():
        reg = Region.query.first()  # municipality = "Rio Grande"
        now = datetime.now(timezone.utc)

        obs = WeatherObservation(
            region_id=reg.id,
            observed_at=now,
            is_forecast=False,
            precipitation_mm=5.0,
            wind_speed=20.0,
            humidity_percent=80.0,
            source="Open-Meteo",
        )
        db.session.add(obs)
        db.session.commit()

        base_risk = calculate_region_risk(reg)
        assert base_risk.method_version == METHOD_VERSION == "v0.3-dinamico"
        comp = base_risk.factors["condicoes_complementares_25pct"]
        assert "eventos_transito_ativos" not in comp and "impacto_transito_pontos" not in comp

        # Corredor de Rio Grande em alerta (e um evento antigo ligado à região): nada muda.
        db.session.add_all([
            TrafficEvent(
                highway="ERS-734 (Corredor Urbano-Litorâneo — Rio Grande ↔ Balneário Cassino)",
                status="Alerta de Alagamento na Pista",
                description="Chuva forte estimada",
                source="Estimativa CLIMAE (previsão dos modelos)",
                reported_at=now,
            ),
            TrafficEvent(region_id=reg.id, status="Crítico", description="legado", source="x", reported_at=now),
        ])
        db.session.commit()

        updated_risk = calculate_region_risk(reg)
        assert updated_risk.score == base_risk.score
        assert updated_risk.factors == base_risk.factors


def test_wind_gets_traffic_points_in_v03(client):
    """Os 3 pts do trânsito foram para o vento: 70 km/h vale 21 pts, a categoria ainda chega a 25."""
    with client.application.app_context():
        reg = Region.query.first()
        now = datetime.now(timezone.utc)
        db.session.add(WeatherObservation(region_id=reg.id, observed_at=now, is_forecast=False,
                                          precipitation_mm=0.0, wind_speed=70.0, humidity_percent=50.0,
                                          source="Open-Meteo"))
        db.session.commit()
        comp = calculate_region_risk(reg, persist=False).factors["condicoes_complementares_25pct"]
        assert comp["pontos"] == 21.0 and comp["maximo"] == 25


def test_corridor_panel_is_labeled_as_estimate(client):
    """Painel 04: fonte é a estimativa do CLIMAE, nunca PRF/Ecosul/DAER."""
    from app.collectors.traffic_collector import HIGHWAY_CORRIDORS, SOURCE_LABEL
    from app.regions_catalog import REGIONS
    data = client.get("/api/traffic").get_json()
    assert len(data) == 7
    assert {d["source"] for d in data} == {SOURCE_LABEL}
    for d in data:
        assert "PRF" not in d["description"] and "Ecosul" not in d["description"]
    catalog = {r["city"] for r in REGIONS}
    for corridor in HIGHWAY_CORRIDORS:
        assert set(corridor["municipalities"]) <= catalog
    template = frontend_source()
    assert "PRF & Ecosul</span>" not in template
    assert "Não é informe da PRF" in template


def test_alerts_pagination_api(client):
    """Valida o endpoint paginado /api/alerts com metadados."""
    with client.application.app_context():
        reg = Region.query.first()
        now = datetime.now(timezone.utc)
        for i in range(7):
            alert = Alert(
                region_id=reg.id,
                triggered_rule=f"Regra Teste #{i}",
                created_at=now,
                channel="PAINEL",
                status="SENT",
                dedup_key=f"test_dedup_key_{i}",
            )
            db.session.add(alert)
        db.session.commit()

    # Página 1 (5 itens)
    res_p1 = client.get("/api/alerts?page=1&per_page=5")
    assert res_p1.status_code == 200
    data_p1 = res_p1.get_json()
    assert data_p1["total"] == 7
    assert data_p1["pages"] == 2
    assert data_p1["current_page"] == 1
    assert data_p1["has_next"] is True
    assert data_p1["has_prev"] is False
    assert len(data_p1["alerts"]) == 5

    # Página 2 (2 itens)
    res_p2 = client.get("/api/alerts?page=2&per_page=5")
    assert res_p2.status_code == 200
    data_p2 = res_p2.get_json()
    assert data_p2["current_page"] == 2
    assert data_p2["has_next"] is False
    assert data_p2["has_prev"] is True
    assert len(data_p2["alerts"]) == 2


def test_weather_summary_and_traffic_api(client):
    """Valida o resumo de camadas do mapa e a API do painel de trânsito."""
    res_summary = client.get("/api/weather-summary")
    assert res_summary.status_code == 200
    data_summary = res_summary.get_json()
    assert data_summary["success"] is True
    assert "summary" in data_summary
    assert len(data_summary["summary"]) == 1
    assert data_summary["summary"][0]["municipality"] == "Rio Grande"

    res_traffic = client.get("/api/traffic")
    assert res_traffic.status_code == 200
    data_traffic = res_traffic.get_json()
    assert len(data_traffic) == 7


def test_prune_expired_data_service(client):
    """Valida a purga automática de previsões antigas e avaliações de risco expiradas."""
    from app.services.pruning_service import prune_expired_data
    from datetime import timedelta

    with client.application.app_context():
        reg = Region.query.first()
        now = datetime.now(timezone.utc)
        expired_time = now - timedelta(hours=36)

        # Previsão antiga (> 24h atrás) -> deve ser purgada
        old_fc = WeatherObservation(
            region_id=reg.id,
            observed_at=expired_time,
            is_forecast=True,
            precipitation_mm=10.0,
            source="Open-Meteo",
        )
        # Previsão recente / futura -> NÃO deve ser purgada
        future_fc = WeatherObservation(
            region_id=reg.id,
            observed_at=now + timedelta(hours=6),
            is_forecast=True,
            precipitation_mm=5.0,
            source="Open-Meteo",
        )
        db.session.add_all([old_fc, future_fc])
        db.session.commit()

        # Executa a purga
        res = prune_expired_data(forecast_retention_hours=24, risk_retention_days=30)
        assert res["status"] == "success"
        assert res["deleted_forecasts"] >= 1

        # A previsão futura deve continuar existindo
        remaining_fc = WeatherObservation.query.filter_by(region_id=reg.id, is_forecast=True).all()
        assert len(remaining_fc) == 1
        assert remaining_fc[0].precipitation_mm == 5.0


def test_monthly_consolidation_service(client, monkeypatch):
    """Valida o cálculo de mês fechado e verificação de consolidação incremental."""
    from app.services import monthly_consolidation as mc
    from app.services.monthly_consolidation import get_closed_month, is_month_consolidated, consolidate_closed_month
    from datetime import datetime

    # Teste de cálculo de data: em 01/11/2026, o mês fechado deve ser 10/2026
    dt_nov = datetime(2026, 11, 1, 3, 0, tzinfo=timezone.utc)
    y, m = get_closed_month(dt_nov)
    assert y == 2026
    assert m == 10

    # Teste em 05/01/2027: o mês fechado deve ser 12/2026
    dt_jan = datetime(2027, 1, 5, 12, 0, tzinfo=timezone.utc)
    y_jan, m_jan = get_closed_month(dt_jan)
    assert y_jan == 2026
    assert m_jan == 12

    # API ERA5 simulada: o teste não depende de rede nem da data em que roda.
    monkeypatch.setattr(mc, "fetch_month_daily", _fake_era5(incomplete_months=()))
    ref = datetime(2026, 11, 7, 3, 0, tzinfo=timezone.utc)
    with client.application.app_context():
        res = consolidate_closed_month(reference_date=ref)
        assert res["status"] == "success"
        assert (res["year"], res["month"]) == (2026, 10)
        assert is_month_consolidated(2026, 10)

        # Segunda verificação no mesmo dia: nada a fazer.
        res = consolidate_closed_month(reference_date=ref)
        assert res["status"] == "already_consolidated"
        assert res["updated_regions"] == 0


def test_power_outage_crowdsourcing_api(client):
    """Valida o módulo de monitoramento de energia elétrica via crowdsourcing e proteção anti-spam."""
    with client.application.app_context():
        reg = Region.query.first()
        assert reg is not None

        # 1. Status inicial deve ser estável
        res = client.get(f"/api/power/status/{reg.id}")
        assert res.status_code == 200
        data = res.get_json()
        assert data["status"] == "stable"
        assert data["reports_30m"] == 0
        assert data["user_can_report"] is True

        # 2. Registra o 1º relato
        res = client.post("/api/power/report", json={"region_id": reg.id, "comment": "Queda de luz no quarteirão"})
        assert res.status_code == 200
        rep_data = res.get_json()
        assert rep_data["success"] is True
        assert rep_data["reports_30m"] == 1
        assert rep_data["status"] == "investigating"

        # 3. Tentativa de relato duplicado do mesmo IP -> deve ser bloqueado com 429
        res_dup = client.post("/api/power/report", json={"region_id": reg.id, "comment": "Tentativa repetida"})
        assert res_dup.status_code == 429
        dup_data = res_dup.get_json()
        assert dup_data["success"] is False
        assert "cooldown_remaining" in dup_data

        # 4. Simula relatos de outros 2 IPs diferentes para atingir >= 3 relatos
        client.post("/api/power/report", json={"region_id": reg.id}, environ_base={"REMOTE_ADDR": "192.168.1.10"})
        res_3 = client.post("/api/power/report", json={"region_id": reg.id}, environ_base={"REMOTE_ADDR": "192.168.1.20"})
        assert res_3.status_code == 200
        data_3 = res_3.get_json()
        assert data_3["reports_30m"] >= 3
        assert data_3["status"] == "outage_reported"


def test_power_restoration_crowdsourcing_api(client):
    """Valida o restabelecimento colaborativo de energia elétrica ('A Luz Voltou')."""
    with client.application.app_context():
        reg = Region.query.first()
        assert reg is not None

        # 1. Cria um relato de falta de energia inicial
        res_rep = client.post("/api/power/report", json={"region_id": reg.id, "comment": "Bairro sem energia"})
        assert res_rep.status_code == 200
        assert res_rep.get_json()["status"] == "investigating"

        # 2. Primeira confirmação ("A Luz Voltou"): é só um voto, o relato continua valendo
        res_rest = client.post("/api/power/restore", json={"region_id": reg.id, "comment": "A luz retornou estável"})
        assert res_rest.status_code == 200
        rest_data = res_rest.get_json()
        assert rest_data["success"] is True
        assert rest_data["restoration_confirmed"] is False
        assert rest_data["status"] == "investigating"
        assert rest_data["reports_30m"] == 1
        assert "outro morador" in rest_data["message"]

        # 3. Confirmação repetida do mesmo IP -> rate limited (429)
        res_dup_rest = client.post("/api/power/restore", json={"region_id": reg.id})
        assert res_dup_rest.status_code == 429
        assert "cooldown_remaining" in res_dup_rest.get_json()

        # 4. Segunda confirmação, de outro IP -> consenso: energia restabelecida
        res_rest_2 = client.post("/api/power/restore", json={"region_id": reg.id},
                                 environ_base={"REMOTE_ADDR": "10.0.0.40"})
        assert res_rest_2.status_code == 200
        rest_2 = res_rest_2.get_json()
        assert rest_2["restoration_confirmed"] is True
        assert rest_2["status"] == "restored"
        assert "Energia Restabelecida" in rest_2["label"]
        assert rest_2["reports_30m"] == 0
        assert rest_2["restored_time"] is not None

        # 5. Se houver nova queda de energia posterior (de outro IP), o status deve voltar para investigando/outage
        res_new_outage = client.post(
            "/api/power/report",
            json={"region_id": reg.id, "comment": "Caiu novamente agora"},
            environ_base={"REMOTE_ADDR": "10.0.0.50"}
        )
        assert res_new_outage.status_code == 200
        assert res_new_outage.get_json()["status"] == "investigating"


def test_power_status_ignores_legacy_probes(client):
    """Sondas antigas (DNS públicos testados do servidor) não influenciam mais o status."""
    from app.models import PowerGridProbe
    from app.services.power_service import get_power_status

    with client.application.app_context():
        reg = Region.query.first()
        # Linhas que ficaram no banco de instalações antigas, todas "offline".
        for provider, host in (("Claro", "1.1.1.1"), ("Vivo", "8.8.8.8"), ("RNP / Regional", "9.9.9.9")):
            db.session.add(PowerGridProbe(region_id=reg.id, name=provider, target_host=host,
                                          target_port=53, provider_name=provider, is_up=False))
        db.session.commit()

        status = get_power_status(reg.id)
        assert status["status"] == "stable"
        assert "telemetry" not in status

        # 1 relato isolado continua sendo só "investigando" (antes, com sondas offline, virava "confirmada").
        res = client.post("/api/power/report", json={"region_id": reg.id},
                          environ_base={"REMOTE_ADDR": "172.16.0.99"})
        assert res.status_code == 200
        assert res.get_json()["status"] == "investigating"

    # As rotas das sondas não existem mais.
    assert client.get(f"/api/power/probes/{reg.id}").status_code == 404
    assert client.post(f"/api/power/probes/check/{reg.id}").status_code in (404, 405)


def test_power_official_bulletins_api(client, monkeypatch):
    """Valida a ingestão, consulta e impacto de notas oficiais da concessionária e Defesa Civil (Fase 3)."""
    monkeypatch.setenv("ADMIN_API_TOKEN", "token-de-teste")
    with client.application.app_context():
        reg = Region.query.first()  # municipality = "Rio Grande"
        assert reg is not None

        # 1. Cria um boletim oficial via POST /api/power/bulletins
        bulletin_payload = {
            "municipality": "Rio Grande",
            "source": "CEEE Grupo Equatorial",
            "headline": "Interrupção emergencial de alimentador na Zona Portuária",
            "body": "Desligamento programado e emergencial para substituição de isoladores avariados por fortes rajadas de vento.",
            "affected_customers": 2400,
            "severity": "critico",
            "status": "ativo"
        }
        res_post = client.post("/api/power/bulletins", json=bulletin_payload,
                               headers={"X-Admin-Token": "token-de-teste"})
        assert res_post.status_code == 201
        post_data = res_post.get_json()
        assert post_data["success"] is True
        assert post_data["bulletin"]["affected_customers"] == 2400

        # 2. Consulta listagem de boletins via GET /api/power/bulletins
        res_get = client.get(f"/api/power/bulletins?municipality=Rio Grande")
        assert res_get.status_code == 200
        bulletins_list = res_get.get_json()
        assert len(bulletins_list) >= 1
        assert bulletins_list[0]["source"] == "CEEE Grupo Equatorial"

        # 3. O status de energia da região deve refletir a confirmação oficial da concessionária
        res_status = client.get(f"/api/power/status/{reg.id}")
        assert res_status.status_code == 200
        status_data = res_status.get_json()
        assert status_data["status"] == "official_outage"
        assert status_data["label"] == "Interrupção de Energia Confirmada por CEEE Grupo Equatorial"
        assert status_data["official_bulletin"] is not None
        assert status_data["official_bulletin"]["affected_customers"] == 2400
        assert status_data["official_bulletin"]["severity"] == "critico"


def test_bulletin_requires_source_and_label_uses_it(client, monkeypatch):
    """Sem fonte o boletim é recusado; o rótulo de confirmação cita a fonte do próprio boletim."""
    from app.models import PowerUtilityBulletin
    from app.services import power_service
    assert not hasattr(power_service, "seed_sample_bulletins_if_empty")
    monkeypatch.setenv("ADMIN_API_TOKEN", "token-de-teste")
    headers = {"X-Admin-Token": "token-de-teste"}
    base = {"municipality": "Rio Grande", "headline": "Queda", "body": "Equipes em campo.",
            "affected_customers": 900}
    for bad in ({}, {"source": ""}, {"source": "   "}, {"source": 123}, {"source": "x" * 81}):
        res = client.post("/api/power/bulletins", json={**base, **bad}, headers=headers)
        assert res.status_code == 400, bad
    with client.application.app_context():
        assert PowerUtilityBulletin.query.count() == 0
        rid = Region.query.first().id

    res = client.post("/api/power/bulletins", json={**base, "source": "  Defesa Civil RS "}, headers=headers)
    assert res.status_code == 201
    assert res.get_json()["bulletin"]["source"] == "Defesa Civil RS"
    status = client.get(f"/api/power/status/{rid}").get_json()
    assert status["label"] == "Interrupção de Energia Confirmada por Defesa Civil RS"
    assert "Concessionária" not in status["label"]






def test_risk_ignores_expired_forecasts(client):
    """Previsões vencidas (horários passados ainda não purgados) não entram no risco nem nas APIs."""
    from datetime import timedelta
    with client.application.app_context():
        reg = Region.query.first()
        hour = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
        for h in range(1, 25):
            # Passado: chuva forte (deve ser ignorada) | Futuro: tempo seco
            db.session.add(WeatherObservation(region_id=reg.id, observed_at=hour - timedelta(hours=h),
                                              is_forecast=True, precipitation_mm=3.0, wind_speed=10.0, source="t"))
            db.session.add(WeatherObservation(region_id=reg.id, observed_at=hour + timedelta(hours=h),
                                              is_forecast=True, precipitation_mm=0.0, wind_speed=10.0, source="t"))
        db.session.add(WeatherObservation(region_id=reg.id, observed_at=hour, is_forecast=False,
                                          precipitation_mm=0.0, wind_speed=5.0, humidity_percent=60.0, source="t"))
        db.session.commit()

        assessment = calculate_region_risk(reg)
        assert assessment.factors["precipitacao_40pct"]["acumulado_previsto_24h_mm"] == 0.0
        assert assessment.score < 25

    summary = client.get("/api/weather-summary?format=list").get_json()
    assert summary[0]["rain_next_24h_mm"] == 0.0


def test_weather_api_has_no_stale_forecast_fallback(client):
    """Sem horários futuros, a previsão de 24h deve vir vazia (sem exibir dados passados)."""
    from datetime import timedelta
    with client.application.app_context():
        reg = Region.query.first()
        past = datetime.now(timezone.utc) - timedelta(hours=5)
        db.session.add(WeatherObservation(region_id=reg.id, observed_at=past, is_forecast=True,
                                          precipitation_mm=10.0, source="t"))
        db.session.commit()
        region_id = reg.id

    data = client.get(f"/api/weather/{region_id}").get_json()
    assert data["forecast_24h"] == []


class _NoTestingConfig:
    SQLALCHEMY_DATABASE_URI = TEST_DATABASE_URL
    SQLALCHEMY_TRACK_MODIFICATIONS = False


def test_create_app_does_not_start_scheduler(monkeypatch):
    """create_app() é usado por scripts e pelo preflight: não pode iniciar o agendador."""
    from app.scheduler import scheduler
    monkeypatch.delenv("DISABLE_SCHEDULER", raising=False)
    monkeypatch.delenv("WERKZEUG_RUN_MAIN", raising=False)
    create_app(_NoTestingConfig)
    assert not scheduler.running


def test_scheduler_skips_reloader_parent_process(monkeypatch):
    """Com debug/reloader ativo, o processo pai (sem WERKZEUG_RUN_MAIN) não inicia o agendador."""
    from app.scheduler import scheduler, init_scheduler
    monkeypatch.delenv("DISABLE_SCHEDULER", raising=False)
    monkeypatch.delenv("WERKZEUG_RUN_MAIN", raising=False)
    app = create_app(_NoTestingConfig)
    app.debug = True
    init_scheduler(app)
    assert not scheduler.running


def test_circular_mean_wind_direction():
    """Direção do vento usa média circular: 350° e 10° = 0° (norte), não 180° (sul)."""
    from app.collectors.open_meteo import _circular_mean_deg
    assert _circular_mean_deg([350, 10]) == 0.0
    assert _circular_mean_deg([340, 350, 20]) == 356.5
    assert _circular_mean_deg([80, 100]) == 90.0
    assert _circular_mean_deg([270, None, 270]) == 270.0
    assert _circular_mean_deg([None, None]) is None
    assert _circular_mean_deg([90, 270]) == 90.0  # opostos: mantém o modelo principal


def test_collector_saves_circular_wind_direction(client):
    """O coletor grava a direção consensual correta nas séries observada e prevista."""
    from datetime import timedelta
    from app.collectors.open_meteo import save_region_weather
    hour = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    times = [(hour + timedelta(hours=h)).strftime("%Y-%m-%dT%H:00") for h in range(3)]
    hourly = {"time": times}
    for suffix, direction in [("_best_match", 350), ("_ecmwf_ifs025", 10), ("_gfs_seamless", 0)]:
        hourly[f"wind_direction_10m{suffix}"] = [direction] * 3
        hourly[f"wind_speed_10m{suffix}"] = [20.0] * 3
        hourly[f"temperature_2m{suffix}"] = [18.0] * 3
    current = {
        "time": times[0],
        "wind_direction_10m_best_match": 355,
        "wind_direction_10m_ecmwf_ifs025": 5,
        "wind_speed_10m_best_match": 20.0,
    }

    with client.application.app_context():
        reg = Region.query.first()
        save_region_weather(reg, {"current": current, "hourly": hourly})
        obs = WeatherObservation.query.filter_by(region_id=reg.id, is_forecast=False).first()
        fcs = WeatherObservation.query.filter_by(region_id=reg.id, is_forecast=True).all()
        assert obs.wind_direction == 0.0
        assert len(fcs) == 3
        assert all(f.wind_direction == 0.0 for f in fcs)


def test_collector_current_rain_blends_models_and_labels_estimates(client):
    """Chuva 'atual' usa a mistura entre modelos (não o maior valor) e os rótulos dizem que é modelo."""
    from datetime import timedelta
    from app.collectors.open_meteo import save_region_weather
    hour = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    past = (hour - timedelta(hours=2)).strftime("%Y-%m-%dT%H:00")
    future = (hour + timedelta(hours=2)).strftime("%Y-%m-%dT%H:00")
    hourly = {"time": [past, future], "precipitation_best_match": [0.0, 0.0]}
    # Só um modelo vê 10 mm agora: antes gravava 10 (máximo); a mistura dá 10 × 0,8 = 8.
    current = {
        "time": hour.strftime("%Y-%m-%dT%H:00"),
        "precipitation_best_match": 10.0,
        "precipitation_ecmwf_ifs025": 0.0,
        "precipitation_gfs_seamless": 0.0,
        "rain_best_match": 10.0,
        "showers_gfs_seamless": 12.0,
    }
    with client.application.app_context():
        reg = Region.query.first()
        save_region_weather(reg, {"current": current, "hourly": hourly})
        now_obs = WeatherObservation.query.filter_by(region_id=reg.id, is_forecast=False, observed_at=hour).one()
        assert now_obs.precipitation_mm == 8.0
        assert now_obs.source.startswith("Estimativa atual do modelo")
        past_obs = WeatherObservation.query.filter(
            WeatherObservation.region_id == reg.id, WeatherObservation.is_forecast.is_(False),
            WeatherObservation.observed_at < hour).one()
        assert past_obs.source.startswith("Estimativa do modelo para horas passadas")
        fc = WeatherObservation.query.filter_by(region_id=reg.id, is_forecast=True).one()
        assert fc.source.startswith("Previsão multi-modelo")


def _fake_era5(missing_last_days: int = 0, incomplete_months: tuple = ("2026-10",)):
    """Série diária simulada do mês pedido; nos meses de `incomplete_months`, os últimos
    `missing_last_days` dias vêm null (ERA5 atrasado)."""
    def fake_fetch(lat, lon, start_date, end_date):
        days = int(end_date[-2:])
        rain = [2.0] * days
        temp = [18.0] * days
        if start_date[:7] in incomplete_months:
            for i in range(days - missing_last_days, days):
                rain[i] = None
                temp[i] = None
        return {
            "precipitation_sum": rain,
            "temperature_2m_mean": temp,
            "temperature_2m_max": [24.0] * days,
            "temperature_2m_min": [12.0] * days,
            "wind_speed_10m_max": [30.0] * days,
        }
    return fake_fetch


def _fake_era5_october(missing_last_days: int = 0):
    return _fake_era5(missing_last_days, incomplete_months=("2026-10",))


def _seed_months(region_ids, months):
    """Grava meses já consolidados (para isolar o mês sob teste da janela de revisão)."""
    from app.models import db, MonthlyClimateSummary
    for rid in region_ids:
        for year, month in months:
            db.session.add(MonthlyClimateSummary(region_id=rid, year=year, month=month, total_rain_mm=1.0))
    db.session.commit()


def test_era5_availability_window():
    """Outubro (último dia 31) só fica disponível a partir de 06/11."""
    from app.services.monthly_consolidation import is_era5_available
    assert not is_era5_available(2026, 10, datetime(2026, 11, 1, 3, 0, tzinfo=timezone.utc))
    assert not is_era5_available(2026, 10, datetime(2026, 11, 5, 23, 0, tzinfo=timezone.utc))
    assert is_era5_available(2026, 10, datetime(2026, 11, 6, 3, 0, tzinfo=timezone.utc))


def test_consolidation_waits_for_era5(client, monkeypatch):
    """No dia 1º, o mês fechado não é consolidado nem consultado na API."""
    from app.models import MonthlyClimateSummary
    from app.services import monthly_consolidation as mc
    calls = []
    monkeypatch.setattr(mc, "fetch_month_daily", lambda *a: calls.append(a) or _fake_era5_october()(*a))
    with client.application.app_context():
        from app.models import Region
        _seed_months([r.id for r in Region.query.all()], [(2026, 8), (2026, 9)])
        res = mc.consolidate_closed_month(reference_date=datetime(2026, 11, 1, 3, 0, tzinfo=timezone.utc))
        assert res["status"] == "awaiting_era5"
        assert calls == []
        assert MonthlyClimateSummary.query.filter_by(year=2026, month=10).count() == 0


def test_consolidation_skips_incomplete_series_and_retries(client, monkeypatch):
    """Série com dias null não é gravada; numa verificação seguinte, com a série completa, consolida."""
    from app.models import MonthlyClimateSummary
    from app.services import monthly_consolidation as mc
    ref = datetime(2026, 11, 7, 3, 0, tzinfo=timezone.utc)
    with client.application.app_context():
        from app.models import Region
        _seed_months([r.id for r in Region.query.all()], [(2026, 8), (2026, 9)])
        monkeypatch.setattr(mc, "fetch_month_daily", _fake_era5_october(missing_last_days=5))
        res = mc.consolidate_closed_month(reference_date=ref)
        assert res["incomplete_regions"] == 1
        assert res["updated_regions"] == 0
        assert MonthlyClimateSummary.query.filter_by(year=2026, month=10).count() == 0

        monkeypatch.setattr(mc, "fetch_month_daily", _fake_era5_october(missing_last_days=0))
        res = mc.consolidate_closed_month(reference_date=ref)
        assert res["updated_regions"] == 1
        rec = MonthlyClimateSummary.query.filter_by(year=2026, month=10).one()
        assert rec.total_rain_mm == 62.0
        assert rec.rainy_days == 31


def test_recent_closed_months_window():
    """A janela cobre os 3 últimos meses fechados, inclusive na virada do ano."""
    from app.services.monthly_consolidation import get_recent_closed_months
    ref = datetime(2027, 2, 10, 3, 0, tzinfo=timezone.utc)
    assert get_recent_closed_months(ref) == [(2026, 11), (2026, 12), (2027, 1)]


def test_consolidation_catches_up_month_pending_at_rollover(client, monkeypatch):
    """Região pendente em outubro quando o mês vira continua sendo tentada em dezembro."""
    from app.models import MonthlyClimateSummary
    from app.services import monthly_consolidation as mc
    with client.application.app_context():
        from app.models import Region
        _seed_months([r.id for r in Region.query.all()], [(2026, 8), (2026, 9)])

        # Novembro: outubro com ERA5 incompleto fica pendente.
        monkeypatch.setattr(mc, "fetch_month_daily", _fake_era5_october(missing_last_days=5))
        mc.consolidate_closed_month(reference_date=datetime(2026, 11, 7, 3, 0, tzinfo=timezone.utc))
        assert MonthlyClimateSummary.query.filter_by(year=2026, month=10).count() == 0

        # Dezembro: o alvo passa a ser novembro, mas outubro (agora completo) é recuperado.
        monkeypatch.setattr(mc, "fetch_month_daily", _fake_era5(incomplete_months=()))
        res = mc.consolidate_closed_month(reference_date=datetime(2026, 12, 7, 3, 0, tzinfo=timezone.utc))
        assert (res["year"], res["month"]) == (2026, 11)
        assert res["status"] == "success"
        assert MonthlyClimateSummary.query.filter_by(year=2026, month=10).count() == 1
        assert MonthlyClimateSummary.query.filter_by(year=2026, month=11).count() == 1


def test_consolidation_window_makes_no_requests_without_gaps(client, monkeypatch):
    """Com os 3 meses já consolidados, nenhuma requisição é feita à API."""
    from app.services import monthly_consolidation as mc
    calls = []
    monkeypatch.setattr(mc, "fetch_month_daily", lambda *a: calls.append(a))
    with client.application.app_context():
        from app.models import Region
        _seed_months([r.id for r in Region.query.all()], [(2026, 8), (2026, 9), (2026, 10)])
        res = mc.consolidate_closed_month(reference_date=datetime(2026, 11, 7, 3, 0, tzinfo=timezone.utc))
        assert res["status"] == "already_consolidated"
        assert calls == []


# ------------------------- Segurança (item 5) -------------------------

def test_run_server_settings_never_expose_debugger():
    """Padrão local com debug; exposto na rede, o debugger é sempre desligado."""
    from run import resolve_server_settings
    assert resolve_server_settings({}) == ("127.0.0.1", 5000, True)
    assert resolve_server_settings({"CLIMAE_HOST": "0.0.0.0"}) == ("0.0.0.0", 5000, False)
    assert resolve_server_settings({"CLIMAE_HOST": "0.0.0.0", "FLASK_DEBUG": "1"})[2] is False
    assert resolve_server_settings({"FLASK_DEBUG": "0"})[2] is False
    assert resolve_server_settings({"CLIMAE_PORT": "8080"})[1] == 8080


def test_secret_key_check_blocks_public_key_when_exposed():
    """Chave vazia/pública: exposto na rede não sobe; local sobe com aviso; chave própria sobe."""
    from run import check_secret_key
    for weak in (None, "", "dev-secret-key", "chave-secreta-desenvolvimento-mvp"):
        can_start, msg = check_secret_key(weak, "0.0.0.0")
        assert can_start is False and "NÃO iniciado" in msg
        can_start, msg = check_secret_key(weak, "127.0.0.1")
        assert can_start is True and msg
    assert check_secret_key("a" * 64, "0.0.0.0") == (True, None)


def test_bulletin_post_requires_admin_token(client, monkeypatch):
    """Boletins 'oficiais' só podem ser criados com o token administrativo correto."""
    from app.models import PowerUtilityBulletin
    payload = {"municipality": "Rio Grande", "headline": "Falso", "body": "Falso",
               "source": "CEEE Grupo Equatorial", "affected_customers": 9999}

    monkeypatch.delenv("ADMIN_API_TOKEN", raising=False)
    assert client.post("/api/power/bulletins", json=payload).status_code == 403
    assert client.post("/api/power/bulletins", json=payload,
                       headers={"X-Admin-Token": ""}).status_code == 403

    monkeypatch.setenv("ADMIN_API_TOKEN", "segredo")
    assert client.post("/api/power/bulletins", json=payload).status_code == 403
    assert client.post("/api/power/bulletins", json=payload,
                       headers={"X-Admin-Token": "errado"}).status_code == 403
    with client.application.app_context():
        assert PowerUtilityBulletin.query.count() == 0

    assert client.post("/api/power/bulletins", json=payload,
                       headers={"X-Admin-Token": "segredo"}).status_code == 201


def test_power_cooldown_ignores_spoofed_forwarded_for(client):
    """Forjar X-Forwarded-For não cria 'novos moradores' para burlar o cooldown."""
    with client.application.app_context():
        reg_id = Region.query.first().id
    first = client.post("/api/power/report", json={"region_id": reg_id})
    assert first.status_code == 200
    for fake_ip in ("1.2.3.4", "5.6.7.8"):
        res = client.post("/api/power/report", json={"region_id": reg_id},
                          headers={"X-Forwarded-For": fake_ip})
        assert res.status_code == 429
    status = client.get(f"/api/power/status/{reg_id}").get_json()
    assert status["reports_30m"] == 1
    assert status["status"] != "outage_reported"


def test_power_ip_cap_blocks_user_agent_rotation(client):
    """Trocar o User-Agent não deixa um único IP disparar 'Falta de Luz Reportada' (3 relatos)."""
    with client.application.app_context():
        reg_id = Region.query.first().id
    codes = [
        client.post("/api/power/report", json={"region_id": reg_id},
                    headers={"User-Agent": f"agente-{i}"}).status_code
        for i in range(4)
    ]
    assert codes == [200, 200, 429, 429]
    status = client.get(f"/api/power/status/{reg_id}").get_json()
    assert status["reports_30m"] == 2
    assert status["status"] != "outage_reported"

    # Outro IP (outro morador) continua podendo relatar e completa os 3 relatos.
    res = client.post("/api/power/report", json={"region_id": reg_id},
                      environ_base={"REMOTE_ADDR": "10.0.0.7"})
    assert res.status_code == 200
    assert client.get(f"/api/power/status/{reg_id}").get_json()["status"] == "outage_reported"


def test_single_restore_cannot_hide_outage(client):
    """Um único 'A Luz Voltou' (mesmo trocando User-Agent) não esconde uma falta de luz relatada."""
    from app.models import PowerOutageReport
    with client.application.app_context():
        reg_id = Region.query.first().id
    for ip in ("10.1.0.1", "10.1.0.2", "10.1.0.3"):
        client.post("/api/power/report", json={"region_id": reg_id}, environ_base={"REMOTE_ADDR": ip})
    assert client.get(f"/api/power/status/{reg_id}").get_json()["status"] == "outage_reported"

    codes = [
        client.post("/api/power/restore", json={"region_id": reg_id},
                    headers={"User-Agent": f"agente-{i}"},
                    environ_base={"REMOTE_ADDR": "10.9.9.9"}).status_code
        for i in range(3)
    ]
    assert codes == [200, 429, 429]
    status = client.get(f"/api/power/status/{reg_id}").get_json()
    assert status["status"] == "outage_reported"
    assert status["restore_confirmations"] == 1
    with client.application.app_context():
        # A confirmação não mexe mais nos relatos gravados.
        assert PowerOutageReport.query.filter_by(region_id=reg_id, is_active=True).count() == 3


def test_late_single_restore_does_not_hide_new_reports(client):
    """Depois do consenso, uma confirmação isolada não esconde relatos de uma nova queda."""
    from datetime import timedelta
    from app.models import PowerOutageReport, PowerRestorationReport
    from app.services.power_service import get_power_status
    with client.application.app_context():
        reg_id = Region.query.first().id
        now = datetime.now(timezone.utc)
        for minutes_ago, h in ((30, "a"), (25, "b")):
            db.session.add(PowerRestorationReport(region_id=reg_id, reporter_hash=h,
                                                  restored_at=now - timedelta(minutes=minutes_ago)))
        for minutes_ago, h in ((10, "x"), (9, "y"), (8, "z")):
            db.session.add(PowerOutageReport(region_id=reg_id, reporter_hash=h, is_active=True,
                                             reported_at=now - timedelta(minutes=minutes_ago)))
        db.session.add(PowerRestorationReport(region_id=reg_id, reporter_hash="c",
                                              restored_at=now - timedelta(minutes=1)))
        db.session.commit()
        status = get_power_status(reg_id)
        assert status["restoration_confirmed"] is True
        assert status["reports_30m"] == 3
        assert status["status"] == "outage_reported"


def test_power_posts_have_global_ip_limit(client):
    """Mais de 30 POSTs em /api/power/* por IP em 10 min recebem 429; GETs e boletins não contam."""
    from app.services import power_service
    with client.application.app_context():
        reg_id = Region.query.first().id
    # Requisições inválidas (400) também contam no limite geral.
    for _ in range(power_service.POWER_POST_LIMIT):
        assert client.post("/api/power/report", json={}).status_code == 400
    blocked = client.post("/api/power/report", json={"region_id": reg_id})
    assert blocked.status_code == 429
    assert "Muitas requisições" in blocked.get_json()["error"]
    assert client.post("/api/power/restore", json={"region_id": reg_id}).status_code == 429
    assert client.get(f"/api/power/status/{reg_id}").status_code == 200
    # Outro IP não é afetado; boletins (com token de admin) ficam fora do limite.
    assert client.post("/api/power/report", json={"region_id": reg_id},
                       environ_base={"REMOTE_ADDR": "10.2.0.1"}).status_code == 200
    assert client.post("/api/power/bulletins", json={}).status_code == 403


def test_power_vote_region_id_is_normalized(client):
    """'1', '01', 1.0 etc. não furam o teto por IP; tipos inválidos dão 400 e região inexistente 404."""
    with client.application.app_context():
        reg_id = Region.query.first().id
    ip = {"REMOTE_ADDR": "9.9.9.9"}
    codes = [
        client.post("/api/power/report", json={"region_id": rid},
                    headers={"User-Agent": repr(rid)}, environ_base=ip).status_code
        for rid in (reg_id, str(reg_id), f"0{reg_id}", f" {reg_id} ")
    ]
    assert codes == [200, 200, 429, 429]
    assert client.get(f"/api/power/status/{reg_id}").get_json()["reports_30m"] == 2

    for bad in (1.0, True, "abc", [reg_id], {"a": 1}, -1, 0):
        for route in ("/api/power/report", "/api/power/restore"):
            res = client.post(route, json={"region_id": bad}, environ_base={"REMOTE_ADDR": "9.9.9.8"})
            assert res.status_code == 400, (route, bad)
    for route in ("/api/power/report", "/api/power/restore"):
        assert client.post(route, json={}).status_code == 400
        assert client.post(route, json=[1]).status_code == 400
        assert client.post(route, json={"region_id": reg_id, "comment": ["x"]}).status_code == 400
        assert client.post(route, json={"region_id": 99999}).status_code == 404


def test_ip_report_limiter_window_and_regions(client):
    """A vaga libera quando o relato mais antigo sai da janela; regiões contam separado."""
    from datetime import timedelta
    from app.services.power_service import IpReportLimiter
    lim = IpReportLimiter("teste", limit=2, window_minutes=30)
    t0 = datetime(2026, 11, 18, 12, 0, tzinfo=timezone.utc)
    assert lim.try_acquire("ip", 1, t0) == (True, 0)
    assert lim.try_acquire("ip", 1, t0 + timedelta(minutes=10)) == (True, 0)
    assert lim.try_acquire("ip", 1, t0 + timedelta(minutes=20)) == (False, 10)
    assert lim.try_acquire("ip", 2, t0 + timedelta(minutes=20)) == (True, 0)
    assert lim.try_acquire("ip", 1, t0 + timedelta(minutes=30, seconds=1)) == (True, 0)


def test_alerts_pagination_is_bounded(client):
    """per_page é limitado e page inválido não quebra a API."""
    data = client.get("/api/alerts?per_page=1000000&page=-3").get_json()
    assert data["current_page"] == 1
    from app.routes.main import MAX_PER_PAGE
    with client.application.app_context():
        reg = Region.query.first()
        now = datetime.now(timezone.utc)
        for i in range(MAX_PER_PAGE + 10):
            db.session.add(Alert(region_id=reg.id, triggered_rule="r", created_at=now,
                                 channel="painel", status="ok", dedup_key=f"k{i}"))
        db.session.commit()
    data = client.get("/api/alerts?per_page=1000000").get_json()
    assert len(data["alerts"]) == MAX_PER_PAGE


def test_occurrences_invalid_dates_return_400(client):
    """Datas malformadas retornam 400 com mensagem, e não erro 500."""
    assert client.get("/api/occurrences?start_date=2026-13-45").status_code == 400
    assert client.get("/api/occurrences?end_date=ontem").status_code == 400
    assert client.get("/api/occurrences?start_date=2026-01-01&end_date=2026-01-31").status_code == 200


def _stub_scheduler_startup_io(monkeypatch):
    """Evita rede nas rotinas que o agendador executa ao iniciar."""
    import app.scheduler as sched_mod
    monkeypatch.delenv("DISABLE_SCHEDULER", raising=False)
    monkeypatch.delenv("WERKZEUG_RUN_MAIN", raising=False)
    monkeypatch.setattr(sched_mod, "run_scheduled_cycle", lambda app: None)
    monkeypatch.setattr(sched_mod, "consolidate_closed_month", lambda *a, **k: None)


def test_run_scheduler_script_starts_even_with_debug_env(monkeypatch):
    """O processo dedicado (uso com WSGI) inicia o agendador mesmo com FLASK_DEBUG=1 no ambiente."""
    from app.scheduler import scheduler
    from scripts import run_scheduler
    _stub_scheduler_startup_io(monkeypatch)
    monkeypatch.setenv("FLASK_DEBUG", "1")
    app = create_app(_NoTestingConfig)
    app.debug = True
    try:
        assert run_scheduler.start(app) is True
        job_ids = {job.id for job in scheduler.get_jobs()}
        assert {"open_meteo_collector", "database_pruning_job", "monthly_climate_consolidator"} <= job_ids
    finally:
        if scheduler.running:
            scheduler.shutdown(wait=False)


def test_run_scheduler_script_shuts_down_on_stop(monkeypatch):
    """Ao receber o pedido de parada (Ctrl+C/SIGTERM), o script encerra o agendador."""
    import signal
    import threading
    from app.scheduler import scheduler
    from scripts import run_scheduler
    _stub_scheduler_startup_io(monkeypatch)
    monkeypatch.setattr(signal, "signal", lambda *a, **k: None)
    stop = threading.Event()
    stop.set()
    try:
        assert run_scheduler.main(create_app(_NoTestingConfig), stop_event=stop) == 0
        assert not scheduler.running
    finally:
        if scheduler.running:
            scheduler.shutdown(wait=False)


def test_run_scheduler_script_respects_disable_flag(monkeypatch):
    """Com DISABLE_SCHEDULER=1 o script não sobe nada e sai com código 1."""
    from app.scheduler import scheduler
    from scripts import run_scheduler
    _stub_scheduler_startup_io(monkeypatch)
    monkeypatch.setenv("DISABLE_SCHEDULER", "1")
    assert run_scheduler.main(create_app(_NoTestingConfig)) == 1
    assert not scheduler.running


def test_wind_direction_weighted_by_speed():
    """Direção média ponderada pela velocidade: vento fraco quase não puxa a média."""
    from app.collectors.open_meteo import _circular_mean_deg
    # Norte a 40 km/h + leste a 2 km/h: fica praticamente norte (sem peso daria 45°).
    assert _circular_mean_deg([0, 90], [40, 2]) == 2.9
    # Opostos com velocidades bem diferentes: vence o vento forte.
    assert _circular_mean_deg([90, 270], [30, 2]) == 90.0
    assert _circular_mean_deg([90, 270], [2, 30]) == 270.0
    # Velocidade faltando ou tudo calmo: volta à média sem peso.
    assert _circular_mean_deg([0, 90], [40, None]) == 45.0
    assert _circular_mean_deg([0, 90], [0, 0]) == 45.0


def test_wind_direction_near_opposite_keeps_main_model():
    """Direções quase opostas (concordância baixa) mantêm o modelo principal em vez de um ângulo arbitrário."""
    from app.collectors.open_meteo import _circular_mean_deg
    assert _circular_mean_deg([90, 268]) == 90.0
    assert _circular_mean_deg([90, 268], [20, 20]) == 90.0


def test_wind_direction_pairs_speed_with_same_model():
    """Direção e velocidade são casadas pelo modelo, mesmo quando um modelo não traz direção."""
    from app.collectors.open_meteo import _aligned_model_series, _wind_direction_at_index
    hourly = {
        "wind_speed_10m": [10],                 # modelo sem direção correspondente
        "wind_direction_10m_best_match": [0],
        "wind_speed_10m_best_match": [40],
        "wind_direction_10m_ecmwf_ifs025": [90],
        "wind_speed_10m_ecmwf_ifs025": [2],
    }
    dirs = _aligned_model_series(hourly, "wind_direction_10m")
    speeds = _aligned_model_series(hourly, "wind_speed_10m")
    assert _wind_direction_at_index(dirs, speeds, 0) == 2.9
    assert _wind_direction_at_index(dirs, speeds, 5) is None


def test_clear_legacy_wind_direction_only_touches_old_observations(client):
    """Apaga só a direção de observações coletadas antes da correção; simulação não grava nada."""
    from datetime import timedelta
    from scripts.clear_legacy_wind_direction import FIX_CUTOFF_UTC, clear_legacy_wind_direction
    with client.application.app_context():
        reg = Region.query.first()
        before = FIX_CUTOFF_UTC - timedelta(days=1)
        after = FIX_CUTOFF_UTC + timedelta(hours=1)

        def obs(hour, collected, forecast=False):
            o = WeatherObservation(region_id=reg.id, observed_at=datetime(2026, 10, 20, hour),
                                   collected_at=collected, is_forecast=forecast,
                                   wind_direction=180.0, wind_speed=10.0, source="teste")
            db.session.add(o)
            return o

        old = obs(0, before)
        old_no_collected = obs(1, None)
        new = obs(2, after)
        old_forecast = obs(3, before, forecast=True)
        db.session.commit()
        # Registros antigos sem collected_at (o default do modelo preenche, então força NULL).
        WeatherObservation.query.filter_by(id=old_no_collected.id).update({"collected_at": None})
        db.session.commit()

        assert clear_legacy_wind_direction(apply=False) == 2
        db.session.expire_all()
        assert old.wind_direction == 180.0  # simulação não altera

        assert clear_legacy_wind_direction(apply=True) == 2
        db.session.expire_all()
        assert old.wind_direction is None
        assert old_no_collected.wind_direction is None
        assert old.wind_speed == 10.0           # só a direção é apagada
        assert new.wind_direction == 180.0      # coletada após a correção
        assert old_forecast.wind_direction == 180.0  # previsões não são tocadas
        assert clear_legacy_wind_direction(apply=True) == 0  # idempotente


def _file_db_app_with_legacy_obs(tmp_path):
    """App com banco SQLite em arquivo e uma observação antiga (direção 180°)."""
    from datetime import timedelta
    from scripts.clear_legacy_wind_direction import FIX_CUTOFF_UTC

    class FileDbConfig:
        TESTING = True
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{(tmp_path / 'climae.db').as_posix()}"
        SQLALCHEMY_TRACK_MODIFICATIONS = False

    app = create_app(FileDbConfig)
    with app.app_context():
        db.create_all()
        reg = Region(municipality="Rio Grande", name="Centro", latitude=-32.0, longitude=-52.1)
        db.session.add(reg)
        db.session.commit()
        db.session.add(WeatherObservation(region_id=reg.id, observed_at=datetime(2026, 10, 20, 0),
                                          collected_at=FIX_CUTOFF_UTC - timedelta(days=1),
                                          is_forecast=False, wind_direction=180.0, source="teste"))
        db.session.commit()
    return app


def _stored_directions(db_file):
    import sqlite3
    con = sqlite3.connect(db_file)
    try:
        return [r[0] for r in con.execute("SELECT wind_direction FROM weather_observations")]
    finally:
        con.close()


def test_clear_legacy_wind_direction_apply_makes_backup_first(tmp_path):
    """Com --apply, o banco é copiado antes; a cópia guarda as direções originais."""
    from scripts import clear_legacy_wind_direction as script
    app = _file_db_app_with_legacy_obs(tmp_path)
    with app.app_context():
        db.engine.dispose()

    assert script.main(["--apply"], app=app) == 0
    with app.app_context():
        db.engine.dispose()

    backups = list(tmp_path.glob("climae.backup-*.db"))
    assert len(backups) == 1
    assert _stored_directions(backups[0]) == [180.0]
    assert _stored_directions(tmp_path / "climae.db") == [None]


def test_clear_legacy_wind_direction_backup_failure_changes_nothing(tmp_path, monkeypatch):
    """Se a cópia de segurança falhar, nada é apagado."""
    from scripts import clear_legacy_wind_direction as script
    app = _file_db_app_with_legacy_obs(tmp_path)

    def broken_backup(*a, **k):
        raise OSError("disco cheio")
    monkeypatch.setattr(script, "backup_sqlite_database", broken_backup)

    assert script.main(["--apply"], app=app) == 1
    with app.app_context():
        db.engine.dispose()
    assert _stored_directions(tmp_path / "climae.db") == [180.0]
    assert not list(tmp_path.glob("climae.backup-*.db"))


def test_backup_sqlite_database_refuses_missing_or_existing(tmp_path):
    """Não copia banco inexistente nem sobrescreve uma cópia já existente."""
    from scripts.clear_legacy_wind_direction import backup_sqlite_database
    with pytest.raises(FileNotFoundError):
        backup_sqlite_database(str(tmp_path / "nao-existe.db"))

    import sqlite3
    src = tmp_path / "x.db"
    sqlite3.connect(src).close()
    when = datetime(2026, 11, 18, 12, 0, 0)
    first = backup_sqlite_database(str(src), now=when)
    assert first.endswith("x.backup-20261118-120000.db")
    with pytest.raises(FileExistsError):
        backup_sqlite_database(str(src), now=when)


# ------------------------- Carga histórica (item 4d) -------------------------

def test_seed_end_date_skips_open_month_and_era5_lag():
    """A carga termina no último mês fechado com ERA5 completo, nunca no mês em andamento."""
    from scripts.seed_monthly_climate import get_seed_end_date
    # 24/10: outubro em andamento -> setembro é o último mês completo.
    assert get_seed_end_date(datetime(2026, 10, 24, 18, 0, tzinfo=timezone.utc)) == "2026-09-30"
    # 03/11: outubro fechado, mas ainda dentro do atraso do ERA5.
    assert get_seed_end_date(datetime(2026, 11, 3, 3, 0, tzinfo=timezone.utc)) == "2026-09-30"
    # 06/11: ERA5 de outubro publicado.
    assert get_seed_end_date(datetime(2026, 11, 6, 3, 0, tzinfo=timezone.utc)) == "2026-10-31"
    # Virada do ano.
    assert get_seed_end_date(datetime(2027, 1, 2, 3, 0, tzinfo=timezone.utc)) == "2026-11-30"


def test_seed_does_not_save_partial_month(client):
    """Mês com dias faltando na série (fim do ERA5 ou mês em andamento) não é gravado."""
    from app.models import Region, MonthlyClimateSummary
    from scripts.seed_monthly_climate import aggregate_and_save_region
    dates = [f"2026-09-{d:02d}" for d in range(1, 31)] + [f"2026-10-{d:02d}" for d in range(1, 22)]
    n = len(dates)
    daily = {
        "time": dates,
        "temperature_2m_mean": [18.0] * n,
        "temperature_2m_max": [24.0] * n,
        "temperature_2m_min": [12.0] * n,
        "precipitation_sum": [2.0] * n,
        "wind_speed_10m_max": [30.0] * n,
    }
    with client.application.app_context():
        region = Region.query.first()
        aggregate_and_save_region(region, daily)
        saved = {(r.year, r.month) for r in MonthlyClimateSummary.query.filter(
            MonthlyClimateSummary.region_id == region.id, MonthlyClimateSummary.year > 0)}
        assert saved == {(2026, 9)}


# --- Estações INMET (medição real) ---

def _inmet_row(dt, chuva="0.0", vel="2.0", tem="20.1"):
    return {
        "DT_MEDICAO": dt.strftime("%Y-%m-%d"), "HR_MEDICAO": dt.strftime("%H00"),
        "CHUVA": chuva, "TEM_INS": tem, "UMD_INS": "80", "VEN_VEL": vel,
        "VEN_RAJ": "5.0", "VEN_DIR": "180", "PRE_INS": "1012.3", "CD_ESTACAO": "A802",
    }


def test_inmet_parse_row_converts_units_and_skips_empty():
    from app.collectors.inmet import parse_inmet_row
    row = parse_inmet_row({"DT_MEDICAO": "2026-11-19", "HR_MEDICAO": "1300", "CHUVA": "1.2",
                           "TEM_INS": "25.4", "VEN_VEL": "10", "VEN_RAJ": None, "UMD_INS": "-9999"})
    assert row["observed_at"] == datetime(2026, 11, 19, 13, tzinfo=timezone.utc)
    assert row["precipitation_mm"] == 1.2
    assert row["wind_speed_kmh"] == 36.0
    assert row["wind_gust_kmh"] is None
    assert row["humidity_percent"] is None
    assert parse_inmet_row({"DT_MEDICAO": "2026-11-19", "HR_MEDICAO": "1300"}) is None
    assert parse_inmet_row({"DT_MEDICAO": "", "HR_MEDICAO": "1300", "CHUVA": "1"}) is None


def test_inmet_collect_without_token_does_nothing(client, monkeypatch):
    from app.collectors import inmet
    monkeypatch.delenv("INMET_TOKEN", raising=False)

    def boom(*a, **k):
        raise AssertionError("não deveria chamar a API sem token")
    monkeypatch.setattr(inmet.http_session, "get", boom)
    assert inmet.collect_inmet_stations()["status"] == "sem_token"


def test_inmet_collect_saves_rows_and_upserts(client, monkeypatch):
    from app.collectors import inmet
    from app.models import StationObservation
    monkeypatch.setenv("INMET_TOKEN", "tok-teste")
    monkeypatch.delenv("INMET_URL_TEMPLATE", raising=False)
    now = datetime(2026, 11, 19, 15, tzinfo=timezone.utc)
    urls = []

    class Resp:
        def __init__(self, code, payload=None):
            self.status_code, self._payload = code, payload
        def json(self):
            return self._payload

    def fake_get(url, timeout=None):
        urls.append(url)
        if "/A802/" in url:
            return Resp(200, [_inmet_row(datetime(2026, 11, 19, 14)), _inmet_row(datetime(2026, 11, 19, 15))])
        if "/A887/" in url:
            return Resp(500)
        return Resp(204)
    monkeypatch.setattr(inmet.http_session, "get", fake_get)

    first = inmet.collect_inmet_stations(now=now)
    assert first["inserted"] == 2 and first["failed"] == ["A887"]
    assert "/2026-11-18/2026-11-19/A802/tok-teste" in urls[0]
    second = inmet.collect_inmet_stations(now=now)
    assert second["inserted"] == 0 and second["updated"] == 2
    assert StationObservation.query.count() == 2


def test_inmet_region_summary_uses_nearest_publishing_station(client):
    from datetime import timedelta
    from app.collectors.inmet import get_region_station_summary, save_station_rows
    now = datetime(2026, 11, 19, 15, 20, tzinfo=timezone.utc)
    base = now.replace(minute=0)
    region = Region.query.first()  # Rio Grande Centro: A802 a ~6 km
    assert get_region_station_summary(region, now=now) is None

    # Leitura velha (5h atrás) na A802 = estação parada; sem outra no raio de 30 km.
    save_station_rows("A802", [_inmet_row(base - timedelta(hours=5))])
    assert get_region_station_summary(region, now=now) is None

    save_station_rows("A802", [_inmet_row(base - timedelta(hours=h), chuva="2.5", vel="5") for h in range(10)])
    summary = get_region_station_summary(region, now=now)
    assert summary["code"] == "A802" and summary["distance_km"] < 10
    assert summary["hours_12h"] == 10
    assert summary["rain_12h_mm"] == 25.0
    assert summary["peak_wind_12h_kmh"] == 18.0

    far = Region(municipality="Chuí", name="Teste longe", latitude=-33.20, longitude=-52.40)
    db.session.add(far)
    db.session.commit()
    assert get_region_station_summary(far, now=now) is None


def test_inmet_window_needs_nine_hours(client):
    from datetime import timedelta
    from app.collectors.inmet import get_region_station_summary, save_station_rows
    now = datetime(2026, 11, 19, 15, 20, tzinfo=timezone.utc)
    base = now.replace(minute=0)
    save_station_rows("A802", [_inmet_row(base - timedelta(hours=h), chuva="9") for h in range(4)])
    summary = get_region_station_summary(Region.query.first(), now=now)
    assert summary["temperature_c"] == 20.1
    assert summary["rain_12h_mm"] is None and summary["peak_wind_12h_kmh"] is None


def test_alert_uses_measured_station_rain(client):
    from datetime import timedelta
    from app.collectors.inmet import save_station_rows
    now = datetime.now(timezone.utc)
    base = now.replace(minute=0, second=0, microsecond=0)
    region = Region.query.first()
    # Modelo estima 0 mm no passado; a estação mediu 3 mm/h por 10 horas = 30 mm.
    db.session.add(WeatherObservation(region_id=region.id, observed_at=base - timedelta(hours=1),
                                      is_forecast=False, precipitation_mm=0.0, wind_speed=5.0, source="modelo"))
    db.session.commit()
    save_station_rows("A802", [_inmet_row(base - timedelta(hours=h), chuva="3.0") for h in range(10)])

    alerts = evaluate_region_alerts(region)
    rain = [a for a in alerts if "CHUVA_INTENSA_24H" in a.dedup_key]
    assert rain, "alerta de chuva deveria disparar com a medição da estação"
    assert "medida na estação INMET A802" in rain[0].triggered_rule
    assert len(rain[0].triggered_rule) <= 100


def test_alert_counts_each_past_hour_once(client):
    """Várias estimativas na mesma hora trazem a mesma chuva: a hora conta uma vez só."""
    from datetime import timedelta
    reg = Region.query.first()
    now = datetime.now(timezone.utc)
    hour = now.replace(minute=0, second=0, microsecond=0)

    def add_hour(start, values):
        for minute, rain in zip((0, 15, 30, 45), values):
            db.session.add(WeatherObservation(region_id=reg.id, observed_at=start + timedelta(minutes=minute),
                                              is_forecast=False, precipitation_mm=rain, source="modelo"))
        db.session.commit()

    def rain_alerts():
        return [a for a in evaluate_region_alerts(reg) if "CHUVA_INTENSA_24H" in a.dedup_key]

    # 8 mm na hora; somando as quatro linhas daria 32 mm e um alerta falso.
    add_hour(hour - timedelta(hours=3), (8.0, 8.0, 8.0, 8.0))
    # Hora cortada pelo início da janela de 12h: não entra na soma.
    add_hour(hour - timedelta(hours=12), (40.0, 40.0, 40.0, 40.0))
    assert rain_alerts() == []

    # Outra hora, com estimativas diferentes: vale a maior (8 + 20 = 28 mm).
    add_hour(hour - timedelta(hours=5), (10.0, 20.0, 15.0, None))
    alerts = rain_alerts()
    assert len(alerts) == 1
    assert "28,0 mm" in alerts[0].triggered_rule


def test_weather_api_exposes_station(client):
    from datetime import timedelta
    from app.collectors.inmet import save_station_rows
    base = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    region_id = Region.query.first().id
    assert client.get(f"/api/weather/{region_id}").get_json()["station"] is None
    save_station_rows("A802", [_inmet_row(base - timedelta(hours=1))])
    station = client.get(f"/api/weather/{region_id}").get_json()["station"]
    assert station["code"] == "A802"
    assert station["observed_at"].endswith("+00:00")
    assert station["rain_12h_mm"] is None


# --- Region.city e manutenção de regiões ---

def test_region_city_synonym_works_in_queries(client):
    assert Region.query.filter_by(city="Rio Grande").count() == 1
    assert Region.query.filter(Region.city == "Rio Grande").count() == 1
    reg = Region.query.first()
    reg.city = "Pelotas"
    db.session.commit()
    assert Region.query.filter_by(municipality="Pelotas").count() == 1
    assert Region(city="Chuí", name="X", latitude=0, longitude=0).municipality == "Chuí"


def _seed_region_rows(region_id, hour):
    from app.models import RiskAssessment, MonthlyClimateSummary, PowerOutageReport
    db.session.add_all([
        WeatherObservation(region_id=region_id, observed_at=hour, is_forecast=False,
                           precipitation_mm=1.0, source="modelo"),
        Alert(region_id=region_id, triggered_rule="teste", channel="painel", status="ok",
              dedup_key=f"reg{region_id}_TESTE"),
        RiskAssessment(region_id=region_id, risk_level="Baixo", score=10, method_version="t"),
        Occurrence(region_id=region_id, event_type="Alagamento", occurred_at=hour, source="teste"),
        MonthlyClimateSummary(region_id=region_id, year=2026, month=10, total_rain_mm=80),
        PowerOutageReport(region_id=region_id, reporter_hash="h" * 64),
    ])
    db.session.commit()


def test_region_dependent_columns_cover_all_region_tables():
    from app.services.region_maintenance import region_dependent_columns
    tables = {model.__tablename__ for model, _ in region_dependent_columns()}
    assert {"weather_observations", "alerts", "risk_assessments", "occurrences",
            "monthly_climate_summaries", "power_outage_reports", "power_restoration_reports",
            "power_utility_bulletins", "traffic_events"} <= tables
    assert "station_observations" not in tables


def test_merge_region_moves_every_table_and_drops_overlaps(client):
    from app.models import RiskAssessment, MonthlyClimateSummary, PowerOutageReport
    from app.services.region_maintenance import merge_region_into
    hour = datetime(2026, 11, 19, 12)
    target = Region.query.first()
    old = Region(municipality="Rio Grande", name="Centro", latitude=-32.03, longitude=-52.09)
    db.session.add(old)
    db.session.commit()
    _seed_region_rows(old.id, hour)
    # O destino já tem a mesma hora e o mesmo mês: os da antiga são descartados.
    db.session.add_all([
        WeatherObservation(region_id=target.id, observed_at=hour, is_forecast=False,
                           precipitation_mm=2.0, source="modelo"),
        MonthlyClimateSummary(region_id=target.id, year=2026, month=10, total_rain_mm=90),
    ])
    db.session.commit()
    old_id = old.id

    result = merge_region_into(old, target)

    assert db.session.get(Region, old_id) is None
    assert result["dropped_duplicates"] == {"monthly_climate_summaries": 1, "weather_observations": 1}
    for model in (Alert, RiskAssessment, Occurrence, PowerOutageReport):
        assert model.query.filter_by(region_id=old_id).count() == 0
        assert model.query.filter_by(region_id=target.id).count() == 1
    assert WeatherObservation.query.filter_by(region_id=target.id).one().precipitation_mm == 2.0
    assert MonthlyClimateSummary.query.filter_by(region_id=target.id).one().total_rain_mm == 90


def test_delete_region_removes_dependents(client):
    from app.models import RiskAssessment, MonthlyClimateSummary, PowerOutageReport
    from app.services.region_maintenance import delete_region_with_dependents
    reg = Region(municipality="Chuí", name="Espúria", latitude=-33.6, longitude=-53.4)
    db.session.add(reg)
    db.session.commit()
    reg_id = reg.id
    _seed_region_rows(reg_id, datetime(2026, 11, 19, 12))

    deleted = delete_region_with_dependents(reg)

    assert db.session.get(Region, reg_id) is None
    assert deleted["alerts"] == 1 and deleted["power_outage_reports"] == 1
    for model in (WeatherObservation, Alert, RiskAssessment, Occurrence, MonthlyClimateSummary, PowerOutageReport):
        assert model.query.filter_by(region_id=reg_id).count() == 0
    assert Region.query.count() == 1


# --- Deduplicação de alertas por janela de 12h ---

def test_alert_repeat_window_ignores_utc_day_turnover(client):
    """Alerta de ontem (formato antigo de chave) 1h atrás segura a regra; após 12h volta a disparar."""
    from datetime import timedelta
    reg = Region.query.first()
    now = datetime.now(timezone.utc)
    db.session.add(WeatherObservation(region_id=reg.id, observed_at=now + timedelta(hours=1),
                                      is_forecast=True, precipitation_mm=40.0, source="modelo"))
    yesterday = (now - timedelta(days=1)).strftime("%Y-%m-%d")
    previous = Alert(region_id=reg.id, triggered_rule="chuva", channel="painel", status="ok",
                     created_at=(now - timedelta(hours=1)).replace(tzinfo=None),
                     dedup_key=f"reg{reg.id}_CHUVA_INTENSA_24H_{yesterday}")
    db.session.add(previous)
    db.session.commit()

    def rain_alerts(alerts):
        return [a for a in alerts if "_CHUVA_INTENSA_24H_" in a.dedup_key]

    assert rain_alerts(evaluate_region_alerts(reg)) == []

    previous.created_at = (now - timedelta(hours=13)).replace(tzinfo=None)
    db.session.commit()
    created = rain_alerts(evaluate_region_alerts(reg))
    assert len(created) == 1
    assert created[0].dedup_key.startswith(f"reg{reg.id}_CHUVA_INTENSA_24H_")
    assert created[0].dedup_key != previous.dedup_key

    # Logo em seguida (mesmo ciclo ou o próximo): não repete.
    assert rain_alerts(evaluate_region_alerts(reg)) == []


# --- /api/weather-summary sem N+1 ---

def test_weather_summary_batches_queries_and_picks_latest(client):
    from datetime import timedelta
    from sqlalchemy import event
    from app.models import RiskAssessment
    hour = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0).replace(tzinfo=None)
    first = Region.query.first()
    regions = [first]
    for i in range(5):
        r = Region(municipality="Pelotas", name=f"R{i}", latitude=-31.7, longitude=-52.3)
        db.session.add(r)
        regions.append(r)
    db.session.commit()
    empty = Region(municipality="Chuí", name="Sem dados", latitude=-33.7, longitude=-53.4)
    db.session.add(empty)
    db.session.commit()

    for idx, r in enumerate(regions):
        db.session.add_all([
            WeatherObservation(region_id=r.id, observed_at=hour - timedelta(hours=2), is_forecast=False,
                               temperature_c=10.0, source="m"),
            # Estimativa "atual" recente (dentro de CURRENT_OBS_MAX_AGE_MINUTES).
            WeatherObservation(region_id=r.id,
                               observed_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=20),
                               is_forecast=False, temperature_c=20.0 + idx, wind_direction=90.0, source="m"),
            # Previsão vencida não entra; 30 horas futuras, só as 24 primeiras contam.
            WeatherObservation(region_id=r.id, observed_at=hour - timedelta(hours=1), is_forecast=True,
                               precipitation_mm=99.0, source="m"),
        ])
        for h in range(30):
            db.session.add(WeatherObservation(region_id=r.id, observed_at=hour + timedelta(hours=h),
                                              is_forecast=True, precipitation_mm=1.0,
                                              rain_probability=40.0 + h, source="m"))
        db.session.add_all([
            RiskAssessment(region_id=r.id, assessed_at=hour - timedelta(hours=3), risk_level="Alto",
                           score=60, method_version="t"),
            RiskAssessment(region_id=r.id,
                           assessed_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=10),
                           risk_level="Moderado",
                           score=30 + idx, method_version="t"),
        ])
    db.session.commit()

    engine = db.engine
    count = {"n": 0}

    def on_exec(*a, **k):
        count["n"] += 1
    event.listen(engine, "before_cursor_execute", on_exec)
    try:
        data = client.get("/api/weather-summary?format=list").get_json()
    finally:
        event.remove(engine, "before_cursor_execute", on_exec)

    assert count["n"] <= 4
    by_id = {row["region_id"]: row for row in data}
    assert len(by_id) == 7
    for idx, r in enumerate(regions):
        row = by_id[r.id]
        assert row["temperature_c"] == 20.0 + idx
        assert row["wind_direction"] == 90.0
        assert row["rain_next_24h_mm"] == 24.0
        assert row["rain_probability"] == 40.0
        assert row["risk_level"] == "Moderado" and row["risk_score"] == 30 + idx
        assert row["observed_at"].endswith("+00:00")
    blank = by_id[empty.id]
    assert blank["temperature_c"] is None and blank["observed_at"] is None
    assert blank["rain_next_24h_mm"] is None and blank["rain_probability"] is None
    # Sem avaliação = sem dado, nunca "Baixo"/0.
    assert blank["risk_level"] is None and blank["risk_score"] is None
    assert blank["risk_assessed_at"] is None


def test_weather_summary_hides_stale_risk(client):
    from datetime import timedelta
    from app.models import RiskAssessment
    from app.routes.main import RISK_MAX_AGE_MINUTES
    region = Region.query.first()
    old = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=RISK_MAX_AGE_MINUTES + 5)
    db.session.add(RiskAssessment(region_id=region.id, assessed_at=old, risk_level="Alto",
                                  score=61, method_version="t"))
    db.session.commit()

    row = next(r for r in client.get("/api/weather-summary?format=list").get_json()
               if r["region_id"] == region.id)
    # Avaliação velha não aparece como atual; a data fica para quem quiser mostrar.
    assert row["risk_level"] is None and row["risk_score"] is None
    assert row["risk_assessed_at"].startswith(old.isoformat()[:16])


def test_map_risk_colors_cover_engine_levels():
    # O mapa já esperou "Médio" (o motor gera "Moderado") e comparava o texto exato,
    # deixando Moderado, "(Provisório)" e Inconclusivo verdes.
    html = frontend_source()
    assert "'Médio'" not in html
    assert "function riskBaseLevel" in html
    assert "startsWith('moderado')" in html


# --- GET /api/risk não grava e não devolve avaliação velha ---

def test_risk_get_never_writes_and_recomputes_stale(client):
    from datetime import timedelta
    from app.models import RiskAssessment
    reg = Region.query.first()
    now = datetime.now(timezone.utc)
    db.session.add(WeatherObservation(region_id=reg.id, observed_at=now + timedelta(hours=1),
                                      is_forecast=True, precipitation_mm=1.0, source="m"))
    db.session.commit()

    # Sem avaliação: calcula na hora, sem gravar.
    data = client.get(f"/api/risk/{reg.id}").get_json()
    assert data["calculado_agora"] is True
    assert data["score"] is not None
    assert RiskAssessment.query.count() == 0

    # Avaliação recente do agendador: devolvida como está.
    db.session.add(RiskAssessment(region_id=reg.id, assessed_at=(now - timedelta(minutes=10)).replace(tzinfo=None),
                                  risk_level="Alto", score=61, method_version="agendador"))
    db.session.commit()
    data = client.get(f"/api/risk/{reg.id}").get_json()
    assert data["calculado_agora"] is False
    assert data["score"] == 61 and data["method_version"] == "agendador"

    # Avaliação velha (agendador parado): recalcula sem gravar.
    RiskAssessment.query.update({"assessed_at": (now - timedelta(days=21)).replace(tzinfo=None)})
    db.session.commit()
    data = client.get(f"/api/risk/{reg.id}").get_json()
    assert data["calculado_agora"] is True
    assert data["method_version"] != "agendador"
    assert RiskAssessment.query.count() == 1


def test_risk_engine_persist_flag(client):
    from app.models import RiskAssessment
    from app.services.risk_engine import calculate_region_risk
    reg = Region.query.first()
    calculate_region_risk(reg, persist=False)  # sem dados: Inconclusivo
    assert RiskAssessment.query.count() == 0
    calculate_region_risk(reg)
    assert RiskAssessment.query.count() == 1


# --- Catálogo único de regiões ---

def test_region_catalog_is_56_unique_regions():
    from collections import Counter
    from app.regions_catalog import REGIONS
    assert len(REGIONS) == 56
    assert len({r["name"] for r in REGIONS}) == 56
    assert set(Counter(r["city"] for r in REGIONS).values()) == {7}


def test_scripts_use_the_shared_catalog():
    from pathlib import Path
    from app.regions_catalog import REGIONS
    import scripts.seed_regions as seed_regions
    assert seed_regions.ALL_REGIONS is REGIONS
    # cleanup_all_regions roda ao ser importado: confere pelo texto.
    cleanup = Path("scripts/cleanup_all_regions.py").read_text(encoding="utf-8")
    assert "CANONICAL_REGIONS = REGIONS" in cleanup and "ALIASES = LEGACY_REGION_NAMES" in cleanup
    assert '{"name":' not in cleanup  # nenhuma região escrita à mão no script


def test_legacy_names_point_to_catalog_regions():
    from app.regions_catalog import LEGACY_REGION_NAMES, REGION_NAMES
    for (city, _old), new in LEGACY_REGION_NAMES.items():
        assert (city, new) in REGION_NAMES


def test_historical_occurrences_resolve_to_catalog_regions():
    from scripts.seed_occurrences import HISTORICAL_EVENTS
    from app.regions_catalog import resolve_region_name
    unresolved = [(e["municipality"], e["region_name"]) for e in HISTORICAL_EVENTS
                  if resolve_region_name(e["municipality"], e["region_name"]) is None]
    assert unresolved == []


def test_readme_region_list_matches_catalog():
    import re
    from pathlib import Path
    from app.regions_catalog import REGIONS
    expected = {}
    for r in REGIONS:
        m = re.match(r".*\((.+)\)$", r["name"])
        expected.setdefault(r["city"], set()).add(m.group(1) if m else r["name"])
    readme = Path("README.md").read_text(encoding="utf-8")
    listed = {city: {i.strip() for i in items.split(",")}
              for city, items in re.findall(r"^\d\. \*\*(.+?):\*\* (.+)\.$", readme, re.M)}
    assert listed == expected


# --- Migrations (Flask-Migrate) ---

def _file_db_app(tmp_path, name):
    class FileConfig:
        TESTING = True
        SQLALCHEMY_DATABASE_URI = "sqlite:///" + (tmp_path / name).as_posix()
        SQLALCHEMY_TRACK_MODIFICATIONS = False
    return create_app(FileConfig)


def _schema_diffs():
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext
    with db.engine.connect() as conn:
        ctx = MigrationContext.configure(conn, opts={"render_as_batch": True})
        return compare_metadata(ctx, db.metadata)


def test_migrations_build_exactly_the_models(tmp_path):
    """Falha se algum modelo mudar sem uma migration correspondente (flask db migrate)."""
    from sqlalchemy import inspect
    from app.db_schema import ensure_schema
    app = _file_db_app(tmp_path, "novo.db")
    with app.app_context():
        assert ensure_schema() == "criado"
        assert _schema_diffs() == []
        assert "station_observations" in inspect(db.engine).get_table_names()
        assert ensure_schema() == "atualizado"
        db.engine.dispose()


def test_legacy_create_all_database_is_stamped_and_upgraded(tmp_path):
    """Banco antigo (create_all, sem alembic_version, sem as tabelas do INMET) não é recriado."""
    from sqlalchemy import inspect, text
    from app.db_schema import ensure_schema
    app = _file_db_app(tmp_path, "legado.db")
    with app.app_context():
        later_tables = {"station_observations", "official_warnings", "official_forecasts", "job_runs",
                        "rate_limit_hits"}  # 0002–0004, 0007 e 0008
        # 0005 só adiciona colunas: o banco legado é criado sem elas, como era antes.
        later_columns = {"mean_max_temp_c", "mean_min_temp_c"}
        legacy_tables = [t for name, t in db.metadata.tables.items() if name not in later_tables]
        db.metadata.create_all(db.engine, tables=legacy_tables)
        with db.engine.begin() as conn:
            for col in sorted(later_columns):
                conn.execute(text(f"ALTER TABLE monthly_climate_summaries DROP COLUMN {col}"))
            conn.execute(text("ALTER TABLE weather_observations DROP COLUMN weather_code"))  # 0009
        db.session.add(Region(municipality="Pelotas", name="Pelotas (Centro)", latitude=-31.7, longitude=-52.3))
        db.session.commit()

        assert ensure_schema() == "legado_marcado"
        assert Region.query.count() == 1
        assert later_tables <= set(inspect(db.engine).get_table_names())
        cols = {c["name"] for c in inspect(db.engine).get_columns("monthly_climate_summaries")}
        assert later_columns <= cols
        assert "weather_code" in {c["name"] for c in inspect(db.engine).get_columns("weather_observations")}
        with db.engine.connect() as conn:
            assert conn.execute(text("select version_num from alembic_version")).scalar() == "0009_weather_code"
        assert _schema_diffs() == []
        db.session.remove()
        db.engine.dispose()


def test_carto_key_comes_from_config_not_from_template():
    """A chave da CARTO sai do .env (CARTO_BASEMAPS_KEY); o template não traz chave fixa."""
    template = frontend_source()
    assert "png?key=" not in template

    class KeyConfig(TestConfig):
        CARTO_BASEMAPS_KEY = "chave-de-teste_123"

    class NoKeyConfig(TestConfig):
        CARTO_BASEMAPS_KEY = ""

    for cfg, expected in ((KeyConfig, 'const cartoKey = "chave-de-teste_123";'), (NoKeyConfig, 'const cartoKey = "";')):
        app = create_app(cfg)
        with app.app_context():
            db.create_all()
            html = app.test_client().get("/").get_data(as_text=True)
            db.session.remove()
            db.drop_all()
        assert expected in html


# --- Avisos oficiais do INMET ---

def _aviso(inmet_id="56455", geocodes="4314407,4315602,5200050", inicio="2026-11-20 09:06",
           fim="2026-11-20 23:59", seq="1", **extra):
    item = {"id": inmet_id, "id_aviso": "28733", "id_sequencia": seq, "descricao": "Tempestade",
            "severidade": "Perigo Potencial", "id_severidade": 6, "aviso_cor": "#FFFE00",
            "inicio": inicio, "fim": fim, "geocodes": geocodes, "encerrado": "False",
            "riscos": ["Chuva entre 20 e 30 mm/h."], "instrucoes": ["Evite áreas alagadas. ", "Ligue 199."]}
    item.update(extra)
    return item


class _AvisosResp:
    def __init__(self, payload, headers=None):
        import json
        self.status_code = payload if isinstance(payload, int) else 200
        self._payload = payload
        self.content = b"" if isinstance(payload, int) else json.dumps(payload).encode()
        self.headers = headers or {}

    def json(self):
        return self._payload


def _fake_avisos(monkeypatch, payloads):
    """
    Cada GET devolve o próximo payload (dict = 200 JSON; int = status HTTP). O HEAD responde
    405 (sem tamanho), então todo ciclo baixa a lista completa.
    """
    from app.collectors import inmet_avisos
    inmet_avisos.reset_download_state()
    queue = list(payloads)
    monkeypatch.setattr(inmet_avisos.http_session, "get", lambda url, timeout=None: _AvisosResp(queue.pop(0)))
    monkeypatch.setattr(inmet_avisos.http_session, "head", lambda url, **kw: _AvisosResp(405))
    sent = []
    monkeypatch.setattr(inmet_avisos, "send_email_notification", lambda s, b: sent.append((s, b)) or "enviado_email")
    return sent


def test_parse_warning_matches_by_geocode_and_converts_brasilia_time():
    from app.collectors.inmet_avisos import parse_warning
    w = parse_warning(_aviso())
    assert w["geocodes"] == "4315602,4314407"  # só os monitorados, na ordem do catálogo
    assert w["starts_at"] == datetime(2026, 11, 20, 12, 6)  # 09:06 BRT = 12:06 UTC
    assert w["ends_at"] == datetime(2026, 11, 21, 2, 59)
    assert w["instructions"] == "Evite áreas alagadas.\nLigue 199."
    assert w["sequence"] == 1 and w["severity_level"] == 6
    assert parse_warning(_aviso(geocodes="5200050,3100104")) is None   # fora da Zona Sul
    assert parse_warning(_aviso(encerrado="True")) is None
    assert parse_warning(_aviso(inicio="")) is None
    assert parse_warning(_aviso(inmet_id="1/../x")) is None


def test_every_catalog_municipality_has_geocode():
    from app.regions_catalog import REGIONS, MUNICIPALITY_GEOCODES
    assert {r["city"] for r in REGIONS} == set(MUNICIPALITY_GEOCODES)


def test_sync_official_warnings_upserts_withdraws_and_notifies_once(client, monkeypatch):
    from app.collectors.inmet_avisos import sync_official_warnings
    from app.models import OfficialWarning
    now = datetime(2026, 11, 20, 10, tzinfo=timezone.utc)
    v2 = _aviso(inmet_id="56470", seq="2")
    sent = _fake_avisos(monkeypatch, [
        {"hoje": [], "futuro": [_aviso(), _aviso(inmet_id="99", geocodes="5200050")]},
        {"hoje": [], "futuro": [_aviso()]},
        500,                                   # falha: não retira nada
        {"hoje": [v2], "futuro": []},          # nova versão substitui a anterior
    ])
    first = sync_official_warnings(now=now)
    assert first == {"status": "ok", "downloaded": True, "active": 1, "new": 1, "withdrawn": 0, "notified": 1}
    assert "Tempestade" in sent[0][0] and "Rio Grande, Pelotas" in sent[0][1]
    assert "20/11/2026 09:06" in sent[0][1]

    second = sync_official_warnings(now=now)
    assert second["new"] == 0 and second["notified"] == 0 and len(sent) == 1

    assert sync_official_warnings(now=now)["status"] == "falha"
    assert OfficialWarning.query.filter(OfficialWarning.withdrawn_at.is_(None)).count() == 1

    fourth = sync_official_warnings(now=now)
    assert fourth["new"] == 1 and fourth["withdrawn"] == 1 and len(sent) == 2
    assert "versão 2" in sent[1][0]
    assert OfficialWarning.query.filter_by(inmet_id="56455").one().withdrawn_at is not None


def test_sync_retries_email_after_smtp_error(client, monkeypatch):
    from app.collectors import inmet_avisos
    now = datetime(2026, 11, 20, 10, tzinfo=timezone.utc)
    _fake_avisos(monkeypatch, [{"hoje": [_aviso()], "futuro": []}] * 2)
    statuses = iter(["erro_envio", "enviado_email"])
    monkeypatch.setattr(inmet_avisos, "send_email_notification", lambda s, b: next(statuses))
    assert inmet_avisos.sync_official_warnings(now=now)["notified"] == 0
    assert inmet_avisos.sync_official_warnings(now=now)["notified"] == 1


def test_sync_rejects_unexpected_format(client, monkeypatch):
    from app.collectors.inmet_avisos import sync_official_warnings
    _fake_avisos(monkeypatch, [{"avisos": []}, ["x"]])
    assert sync_official_warnings()["status"] == "falha"
    assert sync_official_warnings()["status"] == "falha"


def test_official_warnings_api_and_region_weather(client, monkeypatch):
    from datetime import timedelta
    from app.collectors.inmet_avisos import sync_official_warnings
    brt = timezone(timedelta(hours=-3))
    now_brt = datetime.now(timezone.utc).astimezone(brt)
    fmt = "%Y-%m-%d %H:%M"
    em_vigor = _aviso(inicio=(now_brt - timedelta(hours=1)).strftime(fmt), fim=(now_brt + timedelta(hours=5)).strftime(fmt))
    futuro = _aviso(inmet_id="56456", geocodes="4314407",
                    inicio=(now_brt + timedelta(hours=10)).strftime(fmt), fim=(now_brt + timedelta(hours=20)).strftime(fmt))
    vencido = _aviso(inmet_id="56457", inicio=(now_brt - timedelta(hours=9)).strftime(fmt),
                     fim=(now_brt - timedelta(hours=1)).strftime(fmt))
    _fake_avisos(monkeypatch, [{"hoje": [em_vigor, vencido], "futuro": [futuro]}])
    sync_official_warnings()

    listed = client.get("/api/official-warnings").get_json()["warnings"]
    assert [w["id"] for w in listed] == ["56455", "56456"]
    assert listed[0]["in_effect"] is True and listed[1]["in_effect"] is False
    assert listed[0]["municipalities"] == ["Rio Grande", "Pelotas"]
    assert listed[0]["link"] == "https://avisos.inmet.gov.br/56455"
    assert listed[0]["starts_at"].endswith("+00:00")

    region_id = Region.query.first().id  # região de Rio Grande: o aviso só de Pelotas não entra
    weather = client.get(f"/api/weather/{region_id}").get_json()
    assert [w["id"] for w in weather["official_warnings"]] == ["56455"]


def test_prune_removes_old_official_warnings(client):
    from datetime import timedelta
    from app.models import OfficialWarning
    from app.services.pruning_service import prune_old_official_warnings
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    for inmet_id, ended_days_ago in (("1", 10), ("2", 2)):
        db.session.add(OfficialWarning(
            inmet_id=inmet_id, warning_number=inmet_id, event="Tempestade", severity="Perigo",
            starts_at=now - timedelta(days=ended_days_ago, hours=5), ends_at=now - timedelta(days=ended_days_ago),
            geocodes="4314407", first_seen_at=now, last_seen_at=now))
    db.session.commit()
    assert prune_old_official_warnings() == 1
    assert [w.inmet_id for w in OfficialWarning.query.all()] == ["2"]


def test_sync_uses_head_and_downloads_only_on_change_or_hourly(client, monkeypatch):
    import requests
    from datetime import timedelta
    from app.collectors import inmet_avisos
    monkeypatch.delenv("INMET_AVISOS_FULL_REFRESH_MINUTES", raising=False)
    _fake_avisos(monkeypatch, [])
    payload = {"hoje": [_aviso()], "futuro": []}
    size = len(_AvisosResp(payload).content)
    gets, heads = [], []
    head_answers = []

    def fake_get(url, timeout=None):
        gets.append(url)
        return _AvisosResp(payload)

    def fake_head(url, **kw):
        heads.append(url)
        answer = head_answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return _AvisosResp(200, headers={"Content-Length": str(answer)})

    monkeypatch.setattr(inmet_avisos.http_session, "get", fake_get)
    monkeypatch.setattr(inmet_avisos.http_session, "head", fake_head)
    t0 = datetime(2026, 11, 20, 10, tzinfo=timezone.utc)

    assert inmet_avisos.sync_official_warnings(now=t0)["downloaded"] is True       # 1º ciclo: sem HEAD
    assert (len(gets), len(heads)) == (1, 0)

    head_answers.append(size)                                                       # tamanho igual
    same = inmet_avisos.sync_official_warnings(now=t0 + timedelta(minutes=15))
    assert same["status"] == "sem_mudanca" and same["downloaded"] is False
    assert (len(gets), len(heads)) == (1, 1)

    head_answers.append(size + 7)                                                   # tamanho mudou
    assert inmet_avisos.sync_official_warnings(now=t0 + timedelta(minutes=30))["downloaded"] is True
    assert len(gets) == 2

    head_answers.append(requests.ConnectionError("x"))                              # HEAD falhou
    assert inmet_avisos.sync_official_warnings(now=t0 + timedelta(minutes=45))["downloaded"] is True
    assert len(gets) == 3

    head_answers.append(size)                                                       # igual, < 60 min
    assert inmet_avisos.sync_official_warnings(now=t0 + timedelta(minutes=90))["downloaded"] is False
    assert inmet_avisos.sync_official_warnings(now=t0 + timedelta(minutes=105))["downloaded"] is True  # 60 min: sem HEAD
    assert (len(gets), len(heads)) == (4, 4)


def test_sync_does_not_remember_failed_download(client, monkeypatch):
    from datetime import timedelta
    from app.collectors import inmet_avisos
    _fake_avisos(monkeypatch, [500, {"hoje": [_aviso()], "futuro": []}])
    monkeypatch.setattr(inmet_avisos.http_session, "head",
                        lambda url, **kw: _AvisosResp(200, headers={"Content-Length": "123"}))
    t0 = datetime(2026, 11, 20, 10, tzinfo=timezone.utc)
    assert inmet_avisos.sync_official_warnings(now=t0)["status"] == "falha"
    assert inmet_avisos.sync_official_warnings(now=t0 + timedelta(minutes=15))["downloaded"] is True


def test_full_refresh_minutes_from_env(monkeypatch):
    from app.collectors.inmet_avisos import get_full_refresh_minutes
    monkeypatch.setenv("INMET_AVISOS_FULL_REFRESH_MINUTES", "30")
    assert get_full_refresh_minutes() == 30
    for bad in ("abc", "0", "-5"):
        monkeypatch.setenv("INMET_AVISOS_FULL_REFRESH_MINUTES", bad)
        assert get_full_refresh_minutes() == 60


# --- Previsão oficial do INMET por município ---

def _turno(resumo, tmin=18, tmax=31, **extra):
    return {"uf": "RS", "entidade": "Rio Grande", "resumo": resumo, "temp_max": tmax, "temp_min": tmin,
            "dir_vento": "NE-E", "int_vento": "Fracos", "cod_icone": "34",
            "icone": "data:image/png;base64,AAAA", "umidade_max": 100, "umidade_min": 50, **extra}


def _previsao(geocode="4315602", resumo="Muitas nuvens"):
    return {geocode: {
        "20/11/2026": {"manha": _turno(resumo), "tarde": _turno("Chuva isolada"), "noite": _turno("Nublado")},
        "22/11/2026": _turno("Muitas nuvens com possibilidade de chuva isolada", tmin=17, tmax=32),
        "xx/11/2026": _turno("data inválida"),
    }}


def _fake_previsao(monkeypatch, responder):
    """responder(geocode) -> dict (200 JSON) ou int (status HTTP)."""
    from app.collectors import inmet_previsao
    calls = []

    def fake_get(url, timeout=None):
        geocode = url.rsplit("/", 1)[-1]
        calls.append(geocode)
        return _AvisosResp(responder(geocode))
    monkeypatch.setattr(inmet_previsao.http_session, "get", fake_get)
    return calls


def test_parse_forecast_periods_flat_days_and_drops_icons():
    from datetime import date
    from app.collectors.inmet_previsao import parse_forecast
    rows = parse_forecast(_previsao(), "4315602")
    assert [(r["forecast_date"], r["period"]) for r in rows] == [
        (date(2026, 11, 20), "manha"), (date(2026, 11, 20), "tarde"), (date(2026, 11, 20), "noite"),
        (date(2026, 11, 22), "dia"),
    ]
    assert rows[0]["summary"] == "Muitas nuvens" and rows[0]["temp_max"] == 31.0
    assert rows[3]["temp_min"] == 17.0 and rows[0]["icon_code"] == "34"
    assert all("icone" not in r for r in rows)
    assert parse_forecast(_previsao(), "4314407") is None       # geocode de outro município
    assert parse_forecast({"4315602": {}}, "4315602") is None
    assert parse_forecast(["x"], "4315602") is None


def test_sync_official_forecasts_replaces_respects_interval_and_keeps_on_failure(client, monkeypatch):
    from datetime import timedelta
    from app.collectors.inmet_previsao import sync_official_forecasts
    from app.models import OfficialForecast
    monkeypatch.delenv("INMET_PREVISAO_HOURS", raising=False)
    now = datetime(2026, 11, 20, 12, tzinfo=timezone.utc)
    calls = _fake_previsao(monkeypatch, lambda g: _previsao(g))

    assert sync_official_forecasts(now=now) == {"updated": 8, "skipped": 0, "failed": 0}
    assert OfficialForecast.query.count() == 8 * 4

    # Dentro do intervalo de 3 h: nenhuma consulta.
    assert sync_official_forecasts(now=now + timedelta(hours=2)) == {"updated": 0, "skipped": 8, "failed": 0}
    assert len(calls) == 8

    # Depois do intervalo: substitui (não acumula); falha de um município mantém a previsão dele.
    _fake_previsao(monkeypatch, lambda g: 500 if g == "4314407" else _previsao(g, resumo="Céu claro"))
    assert sync_official_forecasts(now=now + timedelta(hours=4)) == {"updated": 7, "skipped": 0, "failed": 1}
    assert OfficialForecast.query.count() == 8 * 4
    pelotas = OfficialForecast.query.filter_by(geocode="4314407", period="manha").one()
    assert pelotas.summary == "Muitas nuvens" and pelotas.fetched_at == datetime(2026, 11, 20, 12)
    rio_grande = OfficialForecast.query.filter_by(geocode="4315602", period="manha").one()
    assert rio_grande.summary == "Céu claro"


def test_region_weather_includes_official_forecast_from_today(client, monkeypatch):
    from datetime import timedelta
    from app.collectors.inmet_previsao import sync_official_forecasts
    brt = timezone(timedelta(hours=-3))
    today = datetime.now(timezone.utc).astimezone(brt).date()
    fmt = lambda d: d.strftime("%d/%m/%Y")
    payload = lambda g: {g: {
        fmt(today - timedelta(days=1)): _turno("Ontem"),
        fmt(today): {"manha": _turno("Manhã nublada"), "noite": _turno("Noite limpa")},
        fmt(today + timedelta(days=2)): _turno("Depois de amanhã", tmin=15, tmax=24),
    }}
    _fake_previsao(monkeypatch, payload)
    sync_official_forecasts()

    region_id = Region.query.first().id  # Rio Grande
    fc = client.get(f"/api/weather/{region_id}").get_json()["official_forecast"]
    assert fc["municipality"] == "Rio Grande" and fc["fetched_at"].endswith("+00:00")
    assert [d["date"] for d in fc["days"]] == [today.isoformat(), (today + timedelta(days=2)).isoformat()]
    assert [p["period"] for p in fc["days"][0]["periods"]] == ["manha", "noite"]
    assert fc["days"][1]["temp_min"] == 15 and fc["days"][1]["periods"][0]["period"] == "dia"


def test_region_weather_without_official_forecast(client):
    region_id = Region.query.first().id
    assert client.get(f"/api/weather/{region_id}").get_json()["official_forecast"] is None


def test_forecast_interval_env(monkeypatch):
    from app.collectors.inmet_previsao import get_interval_hours
    monkeypatch.setenv("INMET_PREVISAO_HOURS", "6")
    assert get_interval_hours() == 6
    for bad in ("abc", "0", "-1"):
        monkeypatch.setenv("INMET_PREVISAO_HOURS", bad)
        assert get_interval_hours() == 3


# --- Normais oficiais INMET 1991–2020 ---

def _xlsx(rows):
    """Planilha .xlsx mínima (texto inline) para testar o leitor sem dependências."""
    import io, zipfile
    from xml.sax.saxutils import escape
    def col(i):
        s = ""
        i += 1
        while i:
            i, r = divmod(i - 1, 26)
            s = chr(65 + r) + s
        return s
    body = "".join(
        f'<row r="{r + 1}">' + "".join(
            f'<c r="{col(c)}{r + 1}" t="inlineStr"><is><t>{escape(str(v))}</t></is></c>' for c, v in enumerate(row)
        ) + "</row>" for r, row in enumerate(rows))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/worksheets/sheet1.xml",
                   '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                   f"<sheetData>{body}</sheetData></worksheet>")
    return buf.getvalue()


def _build_script():
    import importlib.util
    from pathlib import Path
    path = Path(__file__).resolve().parents[1] / "scripts" / "build_inmet_normals.py"
    spec = importlib.util.spec_from_file_location("build_inmet_normals", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_build_inmet_normals_parses_sheets_and_gaps():
    mod = _build_script()
    months = [str(10 + m) for m in range(12)]
    header = [["Normal Climatológica do Brasil 1991-2020"], ["Código", "Nome", "UF"] + ["Mês"] * 12 + ["Ano"]]
    def sheet(value_rows):
        return _xlsx(header + value_rows)
    full = lambda code: [code, "X", "RS"] + months + ["999"]
    gap = lambda code: [code, "X", "RS"] + ["-"] * 12 + ["-"]
    sheets = {
        "ESTAÇÕES": _xlsx([["Nº", "Código", "Nome", "UF", "Lat", "Lon"],
                           ["1", "83985", "PELOTAS", "RS", "-31.78333", "-52.41666"],
                           ["2", "83995", "RIO GRANDE", "RS", "-32.0788", "-52.1677"],
                           ["3", "83997", "SANTA VITORIA DO PALMAR", "RS", "-33.5316", "-53.3502"],
                           ["4", "83967", "PORTO ALEGRE", "RS", "-30.05", "-51.17"]]),
        "PREC": sheet([full("83985"), full("83995"), full("83997"), full("83967")]),
        "PRENDIAS1": sheet([full("83985"), full("83997")]),          # Rio Grande ausente
        "TMEDSECA": sheet([full("83985"), gap("83995"), full("83997")]),
        "TMAX": sheet([full("83985"), full("83997")]),
        "TMIN": sheet([full("83985"), full("83995"), full("83997")]),
    }
    doc = mod.build(sheets)
    assert [s["code"] for s in doc["stations"]] == ["83985", "83995", "83997"]
    pelotas, rio_grande, svp = doc["stations"]
    assert svp["name"] == "Santa Vitória do Palmar" and pelotas["latitude"] == -31.7833
    assert pelotas["months"][0] == {"month": 1, "total_rain_mm": 10.0, "rainy_days": 10, "avg_temp_c": 10.0,
                                    "mean_max_temp_c": 10.0, "mean_min_temp_c": 10.0}
    assert rio_grande["months"][11]["rainy_days"] is None and rio_grande["months"][11]["avg_temp_c"] is None
    assert rio_grande["months"][11]["total_rain_mm"] == 21.0


def test_inmet_normals_json_matches_published_values():
    from app.services.inmet_normals import load_normals
    data = load_normals()
    assert data["period"] == "1991-2020"
    by_code = {s["code"]: s for s in data["stations"]}
    jan = by_code["83985"]["months"][0]
    assert (jan["total_rain_mm"], jan["rainy_days"], jan["avg_temp_c"]) == (115.9, 9, 23.5)
    assert by_code["83985"]["months"][6]["mean_max_temp_c"] == 17.8
    assert by_code["83995"]["months"][7]["avg_temp_c"] is None          # falha publicada (agosto)
    assert all(len(s["months"]) == 12 for s in data["stations"])


def test_region_inmet_normal_nearest_station_and_radius(monkeypatch):
    from app.services.inmet_normals import get_region_inmet_normal
    monkeypatch.delenv("INMET_NORMALS_MAX_DISTANCE_KM", raising=False)
    chui = Region(municipality="Chuí", name="Chuí (Centro)", latitude=-33.6886, longitude=-53.4569)
    normal = get_region_inmet_normal(chui, 7)
    assert normal["station_code"] == "83997" and 15 < normal["distance_km"] < 25
    assert normal["month"] == 7 and normal["period"] == "1991-2020"
    jaguarao = Region(municipality="Jaguarão", name="Jaguarão (Centro)", latitude=-32.5604, longitude=-53.3760)
    assert get_region_inmet_normal(jaguarao, 7) is None
    monkeypatch.setenv("INMET_NORMALS_MAX_DISTANCE_KM", "200")
    assert get_region_inmet_normal(jaguarao, 7) is not None


def test_climate_history_includes_inmet_normal(client):
    region_id = Region.query.first().id  # Rio Grande (Centro)
    data = client.get(f"/api/climate-history/{region_id}?month=1&year=2025").get_json()
    assert data["inmet_normal"]["station_code"] == "83995"
    assert data["inmet_normal"]["total_rain_mm"] == 97.3


def _validate_script():
    import importlib.util
    from pathlib import Path
    path = Path(__file__).resolve().parents[1] / "scripts" / "validate_era5_bdmep.py"
    spec = importlib.util.spec_from_file_location("validate_era5_bdmep", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _bdmep_csv(code, lat, lon, start, hours, rain=lambda t: 0, temp=lambda t: 20.0, skip=lambda t: False):
    """CSV horário no formato do BDMEP (latin-1, ';', vírgula decimal, hora UTC)."""
    from datetime import timedelta
    head = [
        "REGIAO:;S", "UF:;RS", "ESTACAO:;TESTE", f"CODIGO (WMO):;{code}",
        f"LATITUDE:;{str(lat).replace('.', ',')}", f"LONGITUDE:;{str(lon).replace('.', ',')}",
        "ALTITUDE:;10", "DATA DE FUNDACAO:;01/01/01",
        "Data;Hora UTC;PRECIPITAÇÃO TOTAL, HORÁRIO (mm);P;PMAX;PMIN;RAD;TEMPERATURA DO AR (°C);ORV;TMAX;TMIN;"
        "OMAX;OMIN;UMAX;UMIN;UR;DIR;RAJ;VEL;",
    ]
    rows = []
    for i in range(hours):
        t = start + timedelta(hours=i)
        if skip(t):
            r, tt = "", ""
        else:
            r, tt = str(rain(t)).replace(".", ","), str(temp(t)).replace(".", ",")
        rows.append(f"{t:%Y/%m/%d};{t:%H%M} UTC;{r};1010;1010;1010;;{tt};15;{tt};{tt};;;;;80;90;5;2;")
    return "\n".join(head + rows)


def test_bdmep_monthly_summary_local_day_and_completeness():
    from datetime import datetime
    mod = _validate_script()
    # fev/2025 em UTC-3 = 01/02 03:00 UTC até 01/03 02:00 UTC; começa 1 dia antes p/ cobrir tudo.
    start = datetime(2025, 1, 31, 0)
    rain = lambda t: 5.0 if (t.day, t.hour) in ((10, 12), (1, 1)) and t.month in (2, 3) else 0.0
    temp = lambda t: 30.0 if (t.month, t.day, t.hour) == (2, 14, 18) else (-1.0 if (t.month, t.day, t.hour) == (2, 15, 8) else 20.0)
    parsed = mod.parse_station_csv(_bdmep_csv("A802", -32.0, -52.1, start, 24 * 31, rain, temp))
    assert parsed["code"] == "A802" and parsed["latitude"] == -32.0
    feb = mod.monthly_summary(parsed["hours"])[(2025, 2)]
    # 01/03 01:00 UTC = 28/02 22:00 local: a chuva conta em fevereiro.
    assert feb["total_rain_mm"] == 10.0 and feb["rainy_days"] == 2
    assert feb["max_temp_c"] == 30.0 and feb["min_temp_c"] == -1.0
    assert feb["temp_completeness"] == 1.0

    # Sem 4 dias de dados (~86% das horas): o mês não entra.
    gap = lambda t: t.month == 2 and 3 <= t.day <= 6
    parsed = mod.parse_station_csv(_bdmep_csv("A802", -32.0, -52.1, start, 24 * 31, rain, temp, skip=gap))
    feb = mod.monthly_summary(parsed["hours"])[(2025, 2)]
    assert feb["total_rain_mm"] is None and feb["rainy_days"] is None and feb["avg_temp_c"] is None


def test_bdmep_compare_flags_suspect_rain_and_pairs_region():
    mod = _validate_script()
    station = {
        (2025, 1): {"total_rain_mm": 100.0, "rainy_days": 8, "avg_temp_c": 23.0, "max_temp_c": 33.0, "min_temp_c": 14.0},
        (2025, 3): {"total_rain_mm": 1.0, "rainy_days": 0, "avg_temp_c": 22.0, "max_temp_c": 35.0, "min_temp_c": 12.0},
        (2025, 4): {"total_rain_mm": None, "rainy_days": None, "avg_temp_c": None, "max_temp_c": None, "min_temp_c": None},
    }
    era5 = {
        (2025, 1): {"total_rain_mm": 80.0, "rainy_days": 12, "avg_temp_c": 23.5, "max_temp_c": 32.0, "min_temp_c": 15.0},
        (2025, 3): {"total_rain_mm": 87.0, "rainy_days": 13, "avg_temp_c": 22.4, "max_temp_c": 34.0, "min_temp_c": 13.0},
        (2025, 4): {"total_rain_mm": 120.0, "rainy_days": 9, "avg_temp_c": 18.0, "max_temp_c": 27.0, "min_temp_c": 7.0},
    }
    pairs, suspects = mod.compare(station, era5)
    assert suspects == [(2025, 3, 1.0, 87.0)]
    rain_pairs = [p for p in pairs if p[0] == "total_rain_mm"]
    assert rain_pairs == [("total_rain_mm", 2025, 1, 100.0, 80.0)]
    st = mod.stats(pairs)
    assert st["avg_temp_c"][0] == 2 and round(st["avg_temp_c"][1], 2) == 0.45
    assert st["rainy_days"][1] == 4
    assert not mod.is_suspect_rain(5.0, 30.0)  # ERA5 baixo demais p/ julgar

    regions = [{"id": 1, "name": "Perto", "latitude": -32.05, "longitude": -52.1},
               {"id": 2, "name": "Longe", "latitude": -33.5, "longitude": -53.4}]
    assert mod.nearest_region(regions, -32.0, -52.1)[0]["id"] == 1
    assert mod.nearest_region(regions, -30.0, -51.0) is None


def test_bdmep_collect_and_report_from_zip(tmp_path):
    import io, zipfile
    from datetime import datetime
    mod = _validate_script()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("2025/INMET_S_RS_A802_RIO GRANDE_01-01-2025_A_31-12-2025.CSV",
                    _bdmep_csv("A802", -32.0, -52.1, datetime(2025, 1, 1, 3), 24 * 31, rain=lambda t: 0.5).encode("latin-1"))
        zf.writestr("2025/INMET_S_RS_A801_PORTO ALEGRE_01-01-2025_A_31-12-2025.CSV", "ignorada")
    (tmp_path / "2025.zip").write_bytes(buf.getvalue())

    stations = mod.collect_station_months([2025], cache_dir=str(tmp_path))
    assert list(stations) == ["A802"]
    jan = stations["A802"]["months"][(2025, 1)]
    assert jan["total_rain_mm"] == 372.0 and jan["rainy_days"] == 31

    regions = [{"id": 7, "name": "Rio Grande (Centro)", "latitude": -32.035, "longitude": -52.0986}]
    era5 = {7: {(2025, 1): {"total_rain_mm": 300.0, "rainy_days": 20, "avg_temp_c": 21.0, "max_temp_c": 22.0, "min_temp_c": 19.0}}}
    report = mod.render_report(stations, regions, era5, [2025])
    assert "## A802 Rio Grande" in report and "Rio Grande (Centro) (3.9 km)" in report
    assert "| Chuva do mês (mm) | 1 | -72.0 | 72.0 | 372 | 300 |" in report
    assert "| jan | +1.0 |" in report


# --- Média das máximas/mínimas diárias (migration 0005) ---

def test_mean_of_complete_days_requires_every_day():
    from app.services.monthly_consolidation import mean_of_complete_days
    assert mean_of_complete_days([20.0, 22.0, 24.0], 3) == 22.0
    assert mean_of_complete_days([20.0, None, 24.0], 3) is None
    assert mean_of_complete_days([20.0, 22.0], 3) is None
    assert mean_of_complete_days(None, 3) is None


def test_consolidation_saves_daily_means_and_normal(client, monkeypatch):
    from app.models import MonthlyClimateSummary
    from app.services import monthly_consolidation as mc
    monkeypatch.setattr(mc, "fetch_month_daily", _fake_era5(incomplete_months=()))
    with client.application.app_context():
        mc.consolidate_month(2026, 10, reference_date=datetime(2026, 11, 7, tzinfo=timezone.utc))
        rec = MonthlyClimateSummary.query.filter_by(year=2026, month=10).first()
        assert (rec.mean_max_temp_c, rec.mean_min_temp_c) == (24.0, 12.0)
        normal = MonthlyClimateSummary.query.filter_by(year=0, month=10).first()
        assert (normal.mean_max_temp_c, normal.mean_min_temp_c) == (24.0, 12.0)


def test_seed_saves_daily_means_only_for_complete_months(client):
    from app.models import Region, MonthlyClimateSummary
    from scripts.seed_monthly_climate import aggregate_and_save_region
    dates = [f"2026-08-{d:02d}" for d in range(1, 32)] + [f"2026-09-{d:02d}" for d in range(1, 31)]
    n = len(dates)
    t_max = [20.0 if i % 2 == 0 else 22.0 for i in range(n)]   # alternados; setembro (30 dias) tem média 21
    t_min = [10.0] * n
    t_min[40] = None                                          # um dia de setembro sem mínima
    daily = {"time": dates, "temperature_2m_mean": [15.0] * n, "temperature_2m_max": t_max,
             "temperature_2m_min": t_min, "precipitation_sum": [1.0] * n, "wind_speed_10m_max": [20.0] * n}
    with client.application.app_context():
        region = Region.query.first()
        aggregate_and_save_region(region, daily)
        sep = MonthlyClimateSummary.query.filter_by(region_id=region.id, year=2026, month=9).one()
        assert sep.mean_max_temp_c == 21.0 and sep.mean_min_temp_c is None
        aug = MonthlyClimateSummary.query.filter_by(region_id=region.id, year=2026, month=8).one()
        assert aug.mean_min_temp_c == 10.0
        normal_sep = MonthlyClimateSummary.query.filter_by(region_id=region.id, year=0, month=9).one()
        assert normal_sep.mean_max_temp_c == 21.0 and normal_sep.mean_min_temp_c is None


def _daily_temps_fake(calls, missing_dates=()):
    from datetime import date, timedelta
    def fake(lat, lon, start, end):
        calls.append((start, end))
        d, last = date.fromisoformat(start), date.fromisoformat(end)
        times, tmax, tmin = [], [], []
        while d <= last:
            times.append(d.isoformat())
            tmax.append(None if d.isoformat() in missing_dates else 25.0)
            tmin.append(11.0)
            d += timedelta(days=1)
        return {"time": times, "temperature_2m_max": tmax, "temperature_2m_min": tmin}
    return fake


def test_backfill_fills_only_new_columns_and_resumes(client, monkeypatch):
    from app.models import Region, MonthlyClimateSummary
    from scripts import backfill_daily_temp_means as bf
    calls = []
    monkeypatch.setattr(bf, "fetch_daily_temps", _daily_temps_fake(calls, missing_dates=("2025-02-10",)))
    with client.application.app_context():
        rid = Region.query.first().id
        db.session.add_all([
            MonthlyClimateSummary(region_id=rid, year=2025, month=1, avg_temp_c=23.0, max_temp_c=34.0,
                                  min_temp_c=14.0, total_rain_mm=90.0, rainy_days=7, max_wind_kmh=50.0),
            MonthlyClimateSummary(region_id=rid, year=2025, month=2, avg_temp_c=22.0, max_temp_c=33.0,
                                  min_temp_c=13.0, total_rain_mm=80.0, rainy_days=6),
            MonthlyClimateSummary(region_id=rid, year=0, month=1, avg_temp_c=23.0, max_temp_c=34.0,
                                  min_temp_c=14.0, total_rain_mm=90.0, rainy_days=7),
        ])
        db.session.commit()

        result = bf.run_backfill(pause_sec=0)
        assert calls == [("2025-01-01", "2025-02-28")]
        assert (result["filled"], result["missing"]) == (1, 1)
        jan = MonthlyClimateSummary.query.filter_by(year=2025, month=1).one()
        assert (jan.mean_max_temp_c, jan.mean_min_temp_c) == (25.0, 11.0)
        # Colunas antigas intactas.
        assert (jan.avg_temp_c, jan.max_temp_c, jan.min_temp_c, jan.total_rain_mm, jan.rainy_days,
                jan.max_wind_kmh) == (23.0, 34.0, 14.0, 90.0, 7, 50.0)
        feb = MonthlyClimateSummary.query.filter_by(year=2025, month=2).one()
        assert feb.mean_max_temp_c is None and feb.mean_min_temp_c == 11.0   # dia sem máxima
        normal = MonthlyClimateSummary.query.filter_by(year=0, month=1).one()
        assert (normal.mean_max_temp_c, normal.mean_min_temp_c) == (25.0, 11.0)
        assert (normal.max_temp_c, normal.min_temp_c, normal.total_rain_mm) == (34.0, 14.0, 90.0)

        # Nova execução: só o mês que falta é pedido.
        calls.clear()
        monkeypatch.setattr(bf, "fetch_daily_temps", _daily_temps_fake(calls))
        bf.run_backfill(pause_sec=0)
        assert calls == [("2025-02-01", "2025-02-28")]
        assert MonthlyClimateSummary.query.filter_by(year=2025, month=2).one().mean_max_temp_c == 25.0
        calls.clear()
        assert bf.run_backfill(pause_sec=0)["regions"] == 0 and calls == []


def test_backfill_stops_on_api_limit_without_writing(client, monkeypatch):
    from app.models import Region, MonthlyClimateSummary
    from scripts import backfill_daily_temp_means as bf

    def limited(*a, **k):
        raise bf.ApiLimitReached("Daily API request limit exceeded")
    monkeypatch.setattr(bf, "fetch_daily_temps", limited)
    with client.application.app_context():
        rid = Region.query.first().id
        db.session.add(MonthlyClimateSummary(region_id=rid, year=2025, month=1, total_rain_mm=1.0))
        db.session.commit()
        result = bf.run_backfill(pause_sec=0)
        assert result["stopped"].startswith("limite da API") and result["regions"] == 0
        assert MonthlyClimateSummary.query.filter_by(year=2025, month=1).one().mean_max_temp_c is None


def test_backfill_api_limit_detection(monkeypatch):
    from scripts import backfill_daily_temp_means as bf

    class Resp:
        status_code = 429
        text = ""

        def __init__(self, reason):
            self._reason = reason

        def json(self):
            return {"error": True, "reason": self._reason}
    answers = [Resp("Minutely API request limit exceeded. Please try again in one minute."),
               Resp("Daily API request limit exceeded. Please try again tomorrow.")]
    monkeypatch.setattr(bf.requests, "get", lambda *a, **k: answers.pop(0))
    monkeypatch.setattr(bf.time, "sleep", lambda s: None)
    with pytest.raises(bf.ApiLimitReached):
        bf.fetch_daily_temps(-32.0, -52.1, "2025-01-01", "2025-01-31")
    assert answers == []


def test_backfill_simulation_writes_nothing(client, monkeypatch, capsys):
    from app.models import Region, MonthlyClimateSummary
    from scripts import backfill_daily_temp_means as bf
    monkeypatch.setattr(bf, "fetch_daily_temps", lambda *a, **k: pytest.fail("simulação não baixa nada"))
    with client.application.app_context():
        rid = Region.query.first().id
        db.session.add(MonthlyClimateSummary(region_id=rid, year=2025, month=1, total_rain_mm=1.0))
        db.session.commit()
    assert bf.main([], app=client.application) == 0
    assert "1 meses em 1 regiões" in capsys.readouterr().out


def test_climate_history_exposes_daily_means_and_labels(client):
    from app.models import Region, MonthlyClimateSummary
    with client.application.app_context():
        rid = Region.query.first().id
        db.session.add(MonthlyClimateSummary(region_id=rid, year=0, month=7, avg_temp_c=12.5, max_temp_c=25.2,
                                             min_temp_c=3.0, mean_max_temp_c=17.4, mean_min_temp_c=8.6,
                                             total_rain_mm=120.0, rainy_days=12))
        db.session.commit()
    data = client.get(f"/api/climate-history/{rid}?month=7&year=2030").get_json()
    assert data["month_normal"]["mean_max_temp_c"] == 17.4
    assert "médias diárias: mínima de 8,6 °C e máxima de 17,4 °C" in data["outlook_text"]
    assert "extremos do mês, média dos anos: mínima de 3,0 °C e máxima de 25,2 °C" in data["outlook_text"]


def test_climate_panel_labels_extremes_as_mean_of_years():
    template = frontend_source()
    assert "Mín abs:" not in template
    assert "Extremos do mês (média dos anos)" in template and "climNormTempMeans" in template


def test_bdmep_daily_means_need_enough_hours_and_days():
    from datetime import timedelta
    mod = _validate_script()
    start = datetime(2025, 2, 1, 0)
    hours = []
    for h in range(28 * 24):
        t = start + timedelta(hours=h)
        hours.append((t, 0.0, 20.0, 30.0 if t.hour == 15 else 20.0, 10.0 if t.hour == 5 else 15.0))
    feb = mod.monthly_summary(hours)[(2025, 2)]
    assert feb["mean_max_temp_c"] == 30.0 and feb["mean_min_temp_c"] == 10.0
    # Sem 4 dias (~86% dos dias): não entra.
    short = [h for h in hours if not 3 <= h[0].day <= 6]
    assert mod.monthly_summary(short)[(2025, 2)]["mean_max_temp_c"] is None


# --- Estimativa "atual" com limite de idade (achado c) ---

def _old_and_new_obs(region_id, minutes_ago, **values):
    from datetime import timedelta
    observed = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=minutes_ago)
    return WeatherObservation(region_id=region_id, observed_at=observed, is_forecast=False,
                              source="Estimativa atual do modelo (ECMWF + GFS + ICON)", **values)


def test_stale_current_observation_makes_risk_inconclusive(client):
    with client.application.app_context():
        reg = Region.query.first()
        # 12 dias atrás, com chuva forte: não pode virar risco "de agora".
        db.session.add(_old_and_new_obs(reg.id, 12 * 24 * 60, precipitation_mm=30.0, wind_speed=80.0,
                                        humidity_percent=99.0))
        db.session.commit()
        stale = calculate_region_risk(reg, persist=False)
        assert stale.risk_level == "Inconclusivo" and stale.score is None

        db.session.add(_old_and_new_obs(reg.id, 10, precipitation_mm=0.0, wind_speed=10.0, humidity_percent=60.0))
        db.session.commit()
        fresh = calculate_region_risk(reg, persist=False)
        assert fresh.score is not None and not fresh.risk_level.startswith("Inconclusivo")


def test_stale_current_is_ignored_but_forecast_still_counts(client):
    from datetime import timedelta
    with client.application.app_context():
        reg = Region.query.first()
        hour = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0, tzinfo=None)
        db.session.add(_old_and_new_obs(reg.id, 3 * 60, precipitation_mm=40.0, wind_speed=10.0,
                                        humidity_percent=99.0))
        for h in range(1, 4):
            db.session.add(WeatherObservation(region_id=reg.id, observed_at=hour + timedelta(hours=h),
                                              is_forecast=True, precipitation_mm=2.0, wind_speed=10.0,
                                              rain_probability=50.0, source="m"))
        db.session.commit()
        risk = calculate_region_risk(reg, persist=False)
        precip = risk.factors["precipitacao_40pct"]
        assert precip["acumulado_previsto_24h_mm"] == 6.0          # só a previsão, sem os 40 mm velhos
        assert risk.factors["condicoes_complementares_25pct"]["umidade_atual_pct"] == 0.0


def test_weather_api_flags_stale_current(client):
    with client.application.app_context():
        reg = Region.query.first()
        db.session.add(_old_and_new_obs(reg.id, 2 * 60, temperature_c=18.0))
        db.session.commit()
        rid = reg.id
    cur = client.get(f"/api/weather/{rid}").get_json()["current"]
    assert cur["temperature_c"] == 18.0 and cur["stale"] is True and cur["max_age_minutes"] == 90

    with client.application.app_context():
        db.session.add(_old_and_new_obs(rid, 5, temperature_c=21.0))
        db.session.commit()
    cur = client.get(f"/api/weather/{rid}").get_json()["current"]
    assert cur["temperature_c"] == 21.0 and cur["stale"] is False


def test_weather_summary_hides_stale_values(client):
    with client.application.app_context():
        reg = Region.query.first()
        db.session.add(_old_and_new_obs(reg.id, 2 * 60, temperature_c=18.0, wind_speed=30.0,
                                        precipitation_mm=5.0, humidity_percent=90.0))
        db.session.commit()
        rid = reg.id
    row = next(r for r in client.get("/api/weather-summary?format=list").get_json() if r["region_id"] == rid)
    assert row["stale"] is True and row["observed_at"] is not None
    assert all(row[k] is None for k in ("temperature_c", "humidity_percent", "wind_speed",
                                        "wind_speed_kmh", "precipitation_mm"))


def test_corridors_without_recent_data_say_so(client):
    from app.collectors.traffic_collector import NO_DATA_LABEL, update_highway_conditions
    from app.models import TrafficEvent
    with client.application.app_context():
        reg = Region.query.first()   # Rio Grande
        db.session.add(_old_and_new_obs(reg.id, 12 * 24 * 60, precipitation_mm=30.0, wind_speed=80.0))
        db.session.commit()
        update_highway_conditions()
        ers = TrafficEvent.query.filter(TrafficEvent.highway.like("ERS-734%")).one()
        assert ers.status == NO_DATA_LABEL and "Sem estimativa" in ers.description

        db.session.add(_old_and_new_obs(reg.id, 5, precipitation_mm=10.0, wind_speed=10.0))
        db.session.commit()
        update_highway_conditions()
        ers = TrafficEvent.query.filter(TrafficEvent.highway.like("ERS-734%")).one()
        assert ers.status == "Alerta de alagamento na pista"
    template = frontend_source()
    assert "status-nodata" in template and "Dados desatualizados" in template
    # Risco Inconclusivo: cinza e com o motivo, não verde nem "Carregando...".
    assert "Inconclusivo: cinza, nunca verde" in template and "f.warning ||" in template


def test_traffic_panel_hides_old_evaluation_when_collection_stops(client):
    """Corredores só são recalculados no ciclo: avaliação velha não pode sair como atual."""
    from datetime import timedelta
    from app.collectors.traffic_collector import NO_DATA_LABEL, SOURCE_LABEL
    from app.models import TrafficEvent
    now = datetime.now(timezone.utc)
    with client.application.app_context():
        TrafficEvent.query.delete()
        db.session.add_all([
            TrafficEvent(highway="Velha", status="Fluxo Normal", description="Sem retenções.",
                         source="PRF / Ecosul + Telemetria CLIMAE", reported_at=now - timedelta(days=12)),
            TrafficEvent(highway="Nova", status="Atenção na Pista", description="Chuva.",
                         source=SOURCE_LABEL, reported_at=now - timedelta(minutes=5)),
        ])
        db.session.commit()
    rows = {r["highway"]: r for r in client.get("/api/traffic").get_json()}
    assert rows["Velha"]["status"] == NO_DATA_LABEL and rows["Velha"]["source"] == SOURCE_LABEL
    assert "Sem retenções" not in rows["Velha"]["description"]
    assert rows["Nova"]["status"] == "Atenção na Pista" and rows["Nova"]["description"] == "Chuva."


def test_every_risk_level_fits_the_column(client):
    """O SQLite ignora o tamanho do texto; o Postgres recusa a gravação."""
    from app.models import RiskAssessment
    from app.services.risk_engine import classify_score
    limit = RiskAssessment.__table__.c.risk_level.type.length
    levels = [classify_score(s, p) for s in (0, 25, 50, 75) for p in (False, True)]
    with client.application.app_context():
        levels.append(calculate_region_risk(Region.query.first(), persist=False).risk_level)  # sem dados
    assert levels[-1] == "Inconclusivo"
    assert all(len(level) <= limit for level in levels)


def test_map_wind_without_data_is_not_zero():
    template = frontend_source()
    assert "wind_speed ?? 0" not in template


# --- SQLite e Postgres ---

@pytest.mark.skipif(not TEST_DATABASE_URL.startswith("postgresql"), reason="só com TEST_DATABASE_URL do Postgres")
def test_migrations_build_exactly_the_models_on_postgres():
    from sqlalchemy import text
    from app.db_schema import ensure_schema

    def drop_everything():
        db.session.remove()
        db.drop_all()
        with db.engine.begin() as conn:
            conn.execute(text("DROP TABLE IF EXISTS alembic_version"))

    with create_app(TestConfig).app_context():
        drop_everything()
        try:
            assert ensure_schema() == "criado"
            assert _schema_diffs() == []
        finally:
            drop_everything()


def test_datetimes_are_stored_in_utc_and_read_naive(client):
    """O mesmo instante, com fuso, em outro fuso ou já em UTC sem fuso, volta igual nos dois bancos."""
    from datetime import timedelta
    utc = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
    same_instant = [utc, utc.astimezone(timezone(timedelta(hours=-3))), utc.replace(tzinfo=None)]
    with client.application.app_context():
        rid = Region.query.first().id
        db.session.add_all([
            WeatherObservation(region_id=rid, observed_at=dt, is_forecast=False, source="t") for dt in same_instant
        ])
        db.session.commit()
        for dt in same_instant:
            rows = WeatherObservation.query.filter_by(observed_at=dt).all()
            assert [r.observed_at for r in rows] == [datetime(2026, 12, 4, 12, 0)] * 3


@pytest.mark.parametrize("prefix", ["postgres://", "postgresql://"])
def test_postgres_url_is_normalized(prefix):
    import subprocess
    import sys
    code = ("from app.config import Config as C; "
            "print(C.SQLALCHEMY_DATABASE_URI, C.SQLALCHEMY_ENGINE_OPTIONS['pool_pre_ping'])")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True,
                         env={**os.environ, "DATABASE_URL": prefix + "u:s@host/db"})
    assert out.stdout.split() == ["postgresql+psycopg2://u:s@host/db", "True"]


# ---------------------------------------------------------------------------
# Coleta em lote e rotas /api/cron/* (hospedagem sem processo permanente)
# ---------------------------------------------------------------------------

def _open_meteo_payload(temp: float) -> dict:
    """Resposta da Open-Meteo: 12 h passadas, 30 h futuras e o momento atual (a cada 15 min)."""
    now = datetime.now(timezone.utc)
    hour = now.replace(minute=0, second=0, microsecond=0)
    times = [(hour + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M") for h in range(-12, 30)]
    n = len(times)
    return {
        "current": {
            "time": now.replace(minute=now.minute // 15 * 15).strftime("%Y-%m-%dT%H:%M"),
            "temperature_2m": temp, "relative_humidity_2m": 80, "precipitation": 0.0,
            "weather_code": 1, "wind_speed_10m": 10, "wind_direction_10m": 90,
        },
        "hourly": {
            "time": times, "temperature_2m": [temp] * n, "relative_humidity_2m": [80] * n,
            "precipitation": [0.0] * n, "precipitation_probability": [5] * n,
            "wind_speed_10m": [10] * n, "wind_direction_10m": [90] * n,
        },
    }


def test_save_region_weather_batches_and_does_not_duplicate(client):
    from sqlalchemy import event
    from app.collectors.open_meteo import save_region_weather
    region = Region.query.first()
    # 12 h passadas + atual + 24 h de previsão
    assert save_region_weather(region, _open_meteo_payload(10.0)) == {"inserted": 37, "updated": 0}

    statements = []
    listener = lambda conn, cur, statement, *a: statements.append(statement)
    event.listen(db.engine, "before_cursor_execute", listener)
    try:
        result = save_region_weather(region, _open_meteo_payload(20.0))
    finally:
        event.remove(db.engine, "before_cursor_execute", listener)
    assert len(statements) <= 4  # região, leitura, inserção e atualização em lote
    # Normalmente 25 atualizadas; se o relógio virar de quarto de hora no meio, entra linha nova.
    assert result["updated"] >= 23 and result["inserted"] <= 2

    keys = [(o.observed_at, o.is_forecast) for o in WeatherObservation.query.all()]
    assert len(keys) == len(set(keys))
    forecasts = WeatherObservation.query.filter_by(is_forecast=True).all()
    assert sum(f.temperature_c == 20.0 for f in forecasts) == 24
    oldest = WeatherObservation.query.order_by(WeatherObservation.observed_at.asc()).first()
    assert oldest.temperature_c == 10.0  # hora passada já gravada não é reescrita


def test_weather_code_is_saved_and_returned_with_day_flag(client):
    from app.collectors.open_meteo import save_region_weather
    region = Region.query.first()
    save_region_weather(region, _open_meteo_payload(18.0))
    current = WeatherObservation.query.filter_by(is_forecast=False).order_by(
        WeatherObservation.observed_at.desc()).first()
    assert current.weather_code == 1
    assert all(f.weather_code is None for f in WeatherObservation.query.filter_by(is_forecast=True))

    cur = client.get(f"/api/weather/{region.id}").get_json()["current"]
    assert cur["weather_code"] == 1
    assert isinstance(cur["is_day"], bool)


def test_is_daytime_follows_the_sun_in_rio_grande():
    from app.services.current_conditions import is_daytime
    lat, lon = -32.18, -52.16  # Cassino; em dezembro o sol nasce ~05h25 e se põe ~19h55 (UTC-3)
    day = lambda h, m=0: is_daytime(lat, lon, datetime(2026, 12, 15, h, m, tzinfo=timezone.utc))
    assert not day(3) and not day(8, 0)
    assert day(9) and day(15) and day(22, 30)
    assert not day(23, 30)
    # Inverno: às 07h30 locais (10h30 UTC) de junho ainda é noite.
    assert not is_daytime(lat, lon, datetime(2026, 6, 21, 10, 0, tzinfo=timezone.utc))


def test_collect_all_regions_stops_at_budget(client, monkeypatch):
    from app.collectors import open_meteo
    monkeypatch.setattr(open_meteo, "fetch_multi_model_weather",
                        lambda points: pytest.fail("não deveria consultar a API"))
    result = open_meteo.collect_all_regions(budget_seconds=-1)
    assert result["failed"] == result["total_regions"] == 1


def test_cron_routes_require_secret(client, monkeypatch):
    from app.routes import cron
    monkeypatch.setattr(cron, "run_collection_cycle", lambda *a: pytest.fail("não deveria rodar"))
    monkeypatch.delenv("CRON_SECRET", raising=False)
    for headers in ({}, {"Authorization": "Bearer "}, {"Authorization": "Bearer x"}):
        assert client.post("/api/cron/collect", headers=headers).status_code == 401
    monkeypatch.setenv("CRON_SECRET", "segredo-de-teste")
    for headers in ({}, {"Authorization": "Bearer errado"}, {"Authorization": "segredo-de-teste"}):
        assert client.post("/api/cron/collect", headers=headers).status_code == 401
        assert client.post("/api/cron/daily", headers=headers).status_code == 401


def test_cron_collect_runs_once_and_reports_failure(client, monkeypatch):
    from app.models import JobRun
    from app.routes import cron
    from app.services.collection_cycle import JOB_MIN_INTERVAL
    monkeypatch.setenv("CRON_SECRET", "segredo-de-teste")
    headers = {"Authorization": "Bearer segredo-de-teste"}
    calls = []
    monkeypatch.setattr(cron, "run_collection_cycle",
                        lambda budget: calls.append(budget) or {"ok": len(calls) == 1, "failed": [], "steps": {}})

    assert client.post("/api/cron/collect", headers=headers).status_code == 200
    repeated = client.post("/api/cron/collect", headers=headers)  # entrega repetida
    assert repeated.status_code == 200 and "skipped" in repeated.get_json()
    assert len(calls) == 1

    JobRun.query.update({"started_at": datetime.now(timezone.utc) - JOB_MIN_INTERVAL - timedelta(seconds=1)})
    db.session.commit()
    assert client.post("/api/cron/collect", headers=headers).status_code == 500  # ciclo com falha
    assert len(calls) == 2


def test_collection_cycle_continues_after_step_failure(client, monkeypatch):
    from app.services import collection_cycle as cycle

    def broken():
        db.session.add(Region(municipality=None, name="x", latitude=0, longitude=0))
        db.session.flush()  # erro do banco: sem rollback, a sessão fica inválida

    monkeypatch.setattr(cycle, "collect_all_regions", lambda budget_seconds=None: {"total_regions": 1, "success": 1})
    monkeypatch.setattr(cycle, "update_highway_conditions", broken)
    for name in ("collect_inmet_stations", "sync_official_warnings", "sync_official_forecasts"):
        monkeypatch.setattr(cycle, name, lambda: {})
    monkeypatch.setattr(cycle, "run_alert_engine", lambda: Region.query.count())
    summary = cycle.run_collection_cycle()
    assert summary["failed"] == ["highways"] and summary["ok"] is False
    assert summary["steps"]["alerts"] == 1

    monkeypatch.setattr(cycle, "update_highway_conditions", lambda: {})
    monkeypatch.setattr(cycle, "collect_all_regions", lambda budget_seconds=None: {"total_regions": 1, "success": 0})
    assert cycle.run_collection_cycle()["failed"] == ["weather"]  # API fora não lança exceção


def test_vercel_config_matches_app(client):
    import json
    from app.config import BASE_DIR
    from app.services.collection_cycle import JOB_MIN_INTERVAL
    config = json.loads((BASE_DIR / "vercel.json").read_text(encoding="utf-8"))
    assert config["functions"]["wsgi.py"]["maxDuration"] == JOB_MIN_INTERVAL.total_seconds()
    adapter = client.application.url_map.bind("localhost")
    for schedule in config["schedules"].values():
        assert adapter.match(schedule["path"], method=schedule["requestMethod"])[0].startswith("cron.")
    assert client.get("/static/img/climae_logo.png").status_code == 200


@pytest.mark.parametrize("key,starts", [("chave-propria-de-teste", True), ("dev-secret-key", False)])
def test_wsgi_refuses_public_secret_key(key, starts):
    import subprocess
    import sys
    from app.config import BASE_DIR
    env = {**os.environ, "SECRET_KEY": key, "DATABASE_URL": "sqlite:///:memory:"}
    result = subprocess.run([sys.executable, "-B", "-c", "import wsgi; wsgi.app.test_client"],
                            cwd=BASE_DIR, env=env, capture_output=True)
    assert (result.returncode == 0) is starts


def test_collect_groups_neighbor_regions_in_one_point(client, monkeypatch):
    """Regiões na mesma célula dividem a consulta; a falha de um ponto não afeta os outros."""
    from app.collectors import open_meteo
    db.session.add(Region(municipality="Rio Grande", name="Vizinha", latitude=-32.036, longitude=-52.099))
    db.session.add(Region(municipality="Chuí", name="Longe", latitude=-33.69, longitude=-53.46))
    db.session.commit()
    requested = []

    def fake_fetch(points):
        requested.append(points)
        return [_open_meteo_payload(15.0), None]

    monkeypatch.setattr(open_meteo, "fetch_multi_model_weather", fake_fetch)
    result = open_meteo.collect_all_regions()
    assert requested == [[(-32.0350, -52.0986), (-33.69, -53.46)]]
    assert (result["total_regions"], result["success"], result["failed"]) == (3, 2, 1)


def test_fetch_weather_accepts_single_and_multiple_points(monkeypatch):
    from app.collectors import open_meteo
    item = {"current": {}, "hourly": {}}

    class FakeResponse:
        def __init__(self, data): self.data = data
        def raise_for_status(self): pass
        def json(self): return self.data

    def answer(data):
        monkeypatch.setattr(open_meteo.http_session, "get", lambda *a, **k: FakeResponse(data))

    answer(item)
    assert open_meteo.fetch_multi_model_weather([(1, 2)]) == [item]
    answer([item, {"error": True}])
    assert open_meteo.fetch_multi_model_weather([(1, 2), (3, 4)]) == [item, None]
    answer([item])  # quantidade diferente da pedida: não dá para saber qual ponto é qual
    assert open_meteo.fetch_multi_model_weather([(1, 2), (3, 4)]) == [None, None]


def test_rate_limit_is_shared_and_does_not_store_ip_key(client):
    """O limite vale entre processos (fica no banco) e some depois da janela."""
    from app.models import RateLimitHit
    from app.services.power_service import IpReportLimiter, prune_rate_limit_hits
    now = datetime.now(timezone.utc)
    assert IpReportLimiter("x", 1, 30).try_acquire("chave-do-ip", 1, now)[0] is True
    assert IpReportLimiter("x", 1, 30).try_acquire("chave-do-ip", 1, now)[0] is False  # outra instância
    assert IpReportLimiter("y", 1, 30).try_acquire("chave-do-ip", 1, now)[0] is True  # outro limite
    keys = {h.key for h in RateLimitHit.query.all()}
    assert len(keys) == 2 and "chave-do-ip" not in keys
    assert prune_rate_limit_hits(now + timedelta(minutes=31)) == 2


@pytest.mark.parametrize("env,expected", [({}, "10.0.0.1"), ({"VERCEL": "1"}, "203.0.113.9"),
                                          ({"VERCEL": "1", "TRUSTED_PROXY_COUNT": "0"}, "10.0.0.1")])
def test_client_ip_behind_vercel(monkeypatch, env, expected):
    from flask import request
    for name in ("VERCEL", "TRUSTED_PROXY_COUNT"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    app = create_app(TestConfig)
    app.add_url_rule("/ip", view_func=lambda: request.remote_addr)
    res = app.test_client().get("/ip", headers={"X-Forwarded-For": "203.0.113.9"},
                                environ_base={"REMOTE_ADDR": "10.0.0.1"})
    assert res.text == expected


def test_page_does_not_send_visitor_ip_to_geolocation_service(client):
    assert "ipapi" not in client.get("/").text


def test_public_reads_are_cached_by_cdn_but_visitor_data_is_not(client):
    reg_id = Region.query.first().id
    for path in ("/", "/api/regions", f"/api/weather/{reg_id}", "/api/weather-summary", "/api/alerts"):
        assert "s-maxage=300" in client.get(path).headers["Cache-Control"], path
    assert client.get(f"/api/power/status/{reg_id}").headers["Cache-Control"] == "no-store"
    assert client.get("/api/weather/99999").headers["Cache-Control"] == "no-store"  # erro não fica guardado
    assert client.post("/api/power/report", json={"region_id": reg_id}).headers["Cache-Control"] == "no-store"
    assert "s-maxage" not in client.post("/api/cron/collect").headers.get("Cache-Control", "")


# --- Frontend ---

def test_home_is_the_same_for_every_visitor(client):
    """A página fica no cache do CDN: a localidade de um visitante não pode aparecer para outro."""
    plain = client.get("/").data
    client.set_cookie("climae_preferred_region_id", "2")
    assert client.get("/").data == plain


def test_bulletin_page_never_stores_or_exposes_the_token(client):
    from pathlib import Path
    html = client.get("/boletins").get_data(as_text=True)
    form = html[html.index("<form"):html.index("</form>")]
    # Sem "name" e com POST: um envio nativo (script falhou) não leva nenhum campo, nem na URL.
    assert 'method="post"' in form and " name=" not in form
    assert 'type="password"' not in form  # o navegador ofereceria salvar
    script = (Path(__file__).resolve().parents[1] / "public" / "static" / "js" / "boletins.js").read_text(encoding="utf-8")
    assert "'X-Admin-Token': token" in script
    for forbidden in ("setItem", "document.cookie", "location", "console."):
        assert forbidden not in script


def test_br_number_format_uses_comma():
    from app.text_format import br
    assert br(36.3) == "36,3"
    assert br(27.4, 0) == "27"
    assert br(25.0, None) == "25" and br(25.5, None) == "25,5"
