// Página principal: localidade, rodovias, energia, alertas, clima e eventos.
const regionSelect = $('regionSelect');
const REGION_KEY = 'climae_preferred_region_id';
const isCurrent = (id) => String(id) === regionSelect.value;
const regionOption = (id) => [...regionSelect.options].find((o) => o.value === String(id));
const cityName = (id) => regionOption(id)?.parentElement.label || '';

// "Rio Grande (Cassino)" → "Cassino"
function placeName(id) {
    const text = regionOption(id)?.text.trim() || '';
    return text.match(/\((.+)\)/)?.[1] || text;
}

/* ---------- Gráficos ---------- */
Chart.defaults.font.family = "'Hanken Grotesk', system-ui, sans-serif";
Chart.defaults.font.size = 13;
Chart.defaults.animation = false;
const charts = {};
const chartArgs = {};

// Cores dos gráficos vêm do CSS ("--ch-..."), para acompanhar o tema claro/escuro.
const cssVar = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const themed = (v) => (Array.isArray(v) ? v.map(themed) : typeof v === 'string' && v.startsWith('--') ? cssVar(v) : v);

// Duas medidas = duas faixas, cada uma com sua escala, no mesmo eixo horizontal (nunca eixo duplo).
function drawPair(id, labels, rawTop, rawBottom, rawColors) {
    charts[id]?.destroy();
    chartArgs[id] = [labels, rawTop, rawBottom, rawColors];
    const paint = (o) => ({ ...o, color: themed(o.color), fill: themed(o.fill), legend: themed(o.legend) });
    const top = paint(rawTop);
    const bottom = paint(rawBottom);
    const colors = { text: themed(rawColors.text), grid: themed(rawColors.grid) };
    const scale = (cfg, extra) => ({
        stack: 'faixas', offset: true, border: { display: false }, grid: { color: colors.grid },
        ticks: { color: colors.text, maxTicksLimit: 4, callback: (v) => num(v, cfg.tick) }, ...extra,
    });
    charts[id] = new Chart($(id), {
        data: {
            labels,
            datasets: [
                { type: 'line', label: top.label, data: top.data, unit: top.unit, yAxisID: 'a', borderColor: top.color, backgroundColor: top.fill || top.color, fill: top.fill ? 'start' : false, borderWidth: 2.5, pointRadius: 0, pointHoverRadius: 5, pointBackgroundColor: top.color, tension: 0.35 },
                { type: 'bar', label: bottom.label, data: bottom.data, unit: bottom.unit, yAxisID: 'b', backgroundColor: bottom.color, borderRadius: 4, maxBarThickness: 22 },
            ],
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            interaction: { mode: 'index', intersect: false },
            plugins: {
                legend: {
                    align: 'start',
                    onClick: () => {},
                    labels: {
                        color: colors.text, boxWidth: 12, boxHeight: 12,
                        generateLabels: () => [top, bottom].map((s, i) => ({ text: s.label, fillStyle: s.legend || s.color, strokeStyle: 'transparent', fontColor: colors.text, datasetIndex: i })),
                    },
                },
                tooltip: { callbacks: { label: (c) => `${c.dataset.label}: ${num(c.raw, c.dataset.unit)}` } },
            },
            scales: {
                x: { grid: { display: false }, border: { color: colors.grid }, ticks: { color: colors.text, maxRotation: 0, autoSkipPadding: 14 } },
                b: scale(bottom, { stackWeight: bottom.weight || 1, min: 0, max: bottom.max }),
                a: scale(top, { stackWeight: 2, grace: '8%' }),
            },
        },
    });
}

// Virou dia/noite (tema.js): redesenha os gráficos com as cores do novo tema.
document.addEventListener('climae:theme', () => {
    Object.entries(chartArgs).forEach(([id, args]) => drawPair(id, ...args));
});

/* ---------- 01. Condições atuais e previsão ---------- */
function headlineFor(id, cur, forecast) {
    const place = placeName(id) === 'Centro' ? cityName(id) : placeName(id);
    if (!cur || cur.stale || !hasValue(cur.temperature_c)) return `${place}: sem dado recente`;
    const now = `${place}: ${num(cur.temperature_c, ' °C')}`;
    if (cur.precipitation_mm > 0) return `${now}, com chuva estimada agora`;
    if (!forecast.length) return now;
    const wet = forecast.find((f) => f.precipitation_mm >= 0.2 || f.rain_probability >= 50);
    if (wet) {
        const day = (d) => d.toLocaleDateString('pt-BR', { timeZone: 'America/Sao_Paulo' });
        const when = parseUTC(wet.time);
        return `${now}, com chuva possível a partir das ${parseInt(formatBRT(wet.time, true), 10)}h${day(when) === day(new Date()) ? '' : ' de amanhã'}`;
    }
    const some = forecast.some((f) => f.precipitation_mm > 0 || f.rain_probability >= 20);
    return `${now}, ${some ? 'com pouca chance de chuva' : 'sem chuva prevista'} nas próximas 24 horas`;
}

/* Ilustração da condição (código WMO da estimativa atual). Formas chapadas em amarelo e branco. */
const WX_SUN = '<g class="wx-rays" stroke="#ffd93b" stroke-width="7" stroke-linecap="round">'
    + '<line x1="100" y1="12" x2="100" y2="28"/><line x1="100" y1="132" x2="100" y2="148"/>'
    + '<line x1="32" y1="80" x2="48" y2="80"/><line x1="152" y1="80" x2="168" y2="80"/>'
    + '<line x1="52" y1="32" x2="63" y2="43"/><line x1="137" y1="117" x2="148" y2="128"/>'
    + '<line x1="148" y1="32" x2="137" y2="43"/><line x1="63" y1="117" x2="52" y2="128"/></g>'
    + '<circle class="wx-core" cx="100" cy="80" r="36" fill="#ffd93b"/>';
const WX_MOON = '<g fill="#fff"><circle class="wx-star" cx="48" cy="40" r="3"/><circle class="wx-star" cx="164" cy="34" r="2.5"/><circle class="wx-star" cx="40" cy="112" r="2"/></g>'
    + '<path class="wx-core" d="M118 34 a46 46 0 1 0 32 76 a38 38 0 0 1 -32 -76 z" fill="#ffd93b"/>';
const wxCloud = (fill, transform, cls = '') => `<g transform="${transform}"><path class="wx-cloud ${cls}" fill="${fill}" d="M58 120 h92 a28 28 0 0 0 0-56 a40 40 0 0 0-74-8 a30 30 0 0 0-18 64 z"/></g>`;
const wxDrops = (color, cls = '') => `<g class="${cls}" stroke="${color}" stroke-width="5" stroke-linecap="round">`
    + [70, 100, 130].map((x) => `<line class="wx-drop" x1="${x}" y1="112" x2="${x - 6}" y2="126"/>`).join('') + '</g>';
const wxSnow = '<g class="wx-snow" fill="#fff">' + [70, 100, 130].map((x) => `<circle class="wx-drop" cx="${x}" cy="118" r="5"/>`).join('') + '</g>';

function weatherArt(code, isDay, rainingNow) {
    const sky = isDay === false ? WX_MOON : WX_SUN;
    const small = `<g transform="translate(-26 -16) scale(.85)">${sky}</g>`;
    if (code >= 95) return ['Tempestade', wxCloud('#c7d2ff', 'translate(0 -24)') + wxDrops('#fff') + '<path class="wx-bolt" d="M104 98 L84 130 h18 l-10 26 L124 116 h-18 l10 -18 z" fill="#ffd93b"/>'];
    if ((code >= 71 && code <= 77) || code === 85 || code === 86) return ['Neve', wxCloud('#fff', 'translate(0 -20)') + wxSnow];
    if (code >= 51 && code <= 57) return ['Garoa', wxCloud('#fff', 'translate(0 -20)') + wxDrops('#ffd93b')];
    if (code >= 61 || rainingNow) return ['Chuva', wxCloud('#fff', 'translate(0 -20)') + wxDrops('#ffd93b')];
    if (code === 45 || code === 48) return ['Nevoeiro', wxCloud('#a9c4ff', 'translate(0 -26)') + '<g class="wx-fog" stroke="#fff" stroke-width="7" stroke-linecap="round"><line x1="40" y1="118" x2="150" y2="118"/><line x1="60" y1="138" x2="170" y2="138"/></g>'];
    if (code === 3) return ['Nublado', wxCloud('#a9c4ff', 'translate(-28 -18) scale(.9)', 'back') + wxCloud('#fff', 'translate(10 18)')];
    if (code === 2) return ['Parcialmente nublado', small + wxCloud('#fff', 'translate(20 22)')];
    return [code === 1 ? 'Poucas nuvens' : 'Céu limpo', sky];
}

function renderWeatherArt(cur) {
    const show = cur && !cur.stale && Number.isInteger(cur.weather_code);
    $('wxArt').hidden = !show;
    if (!show) return;
    const [label, body] = weatherArt(cur.weather_code, cur.is_day, cur.precipitation_mm >= 0.2);
    $('wxSvg').innerHTML = `<svg viewBox="0 0 200 160" focusable="false">${body}</svg>`;
    $('wxLabel').textContent = label;
}

async function loadRegionWeather(id) {
    const data = await getJSON(`/api/weather/${id}`);
    if (!isCurrent(id)) return;
    const cur = data.current;
    const forecast = Array.isArray(data.forecast_24h) ? data.forecast_24h : [];

    $('headline').textContent = headlineFor(id, cur, forecast);
    renderWeatherArt(cur);
    $('valTemp').textContent = num(cur?.temperature_c, ' °C');
    $('valHum').textContent = num(cur?.humidity_percent, '%', 0);
    $('valWind').textContent = hasValue(cur?.wind_speed_kmh) ? `${num(cur.wind_speed_kmh, ' km/h')} ${degreesToCardinal(cur.wind_direction)}` : '--';
    $('valPrecip').textContent = num(cur?.precipitation_mm, ' mm');
    $('valProb').textContent = num(cur?.rain_probability, '%', 0);
    $('weatherMeta').textContent = cur
        ? `ECMWF, GFS e ICON, ${formatBRT(cur.observed_at)}.`
        : 'Sem estimativa para esta localidade.';

    const stale = Boolean(cur?.stale);
    $('staleNotice').hidden = !stale;
    $('staleNotice').textContent = stale
        ? `Dados desatualizados: a última estimativa é de ${formatBRT(cur.observed_at)} (mais de ${cur.max_age_minutes} min). Os valores abaixo não descrevem o agora.`
        : '';

    const st = data.station;
    $('stationMeta').hidden = !st;
    if (st) {
        $('stationMeta').innerHTML = `<span class="tag tag-of">Medido pelo INMET</span> Estação ${esc(st.name)} (${esc(st.code)}), a ${num(st.distance_km)} km, em ${formatBRT(st.observed_at)}: `
            + `<strong>${num(st.temperature_c, ' °C')}</strong>, umidade ${num(st.humidity_percent, '%', 0)}, vento ${num(st.wind_speed_kmh, ' km/h')}, chuva em 12 h ${num(st.rain_12h_mm, ' mm')}. Dado bruto, sem validação.`;
    }

    renderWarnings(data.official_warnings || []);
    renderOfficialForecast(data.official_forecast, id);

    // Sem horários futuros (ex.: coleta parada): avisa em vez de exibir um gráfico vazio.
    $('forecastChart').hidden = !forecast.length;
    $('forecastEmpty').hidden = forecast.length > 0;
    charts.forecastChart?.destroy();
    delete charts.forecastChart;
    delete chartArgs.forecastChart;
    if (!forecast.length) return;
    drawPair('forecastChart', forecast.map((f) => `${parseInt(formatBRT(f.time, true), 10)}h`),
        { label: 'Temperatura', data: forecast.map((f) => f.temperature_c), unit: ' °C', tick: '°', color: '--ch-hero-line', fill: '--ch-hero-fill' },
        { label: 'Chance de chuva', data: forecast.map((f) => f.rain_probability), unit: '%', tick: '%', color: '--ch-hero-bar', max: 100 },
        { text: '--ch-hero-text', grid: '--ch-hero-grid' });
}

function renderWarnings(list) {
    $('officialWarnings').innerHTML = list.map((w) => {
        const when = w.in_effect ? `Em vigor até ${formatBRT(w.ends_at)}` : `De ${formatBRT(w.starts_at)} até ${formatBRT(w.ends_at)}`;
        const color = /^#[0-9a-fA-F]{6}$/.test(w.color || '') ? w.color : '#ffd93b';
        const link = /^https:\/\//.test(w.link || '') ? `<a href="${esc(w.link)}" target="_blank" rel="noopener noreferrer">Ver aviso</a>` : '';
        return `<section class="warning" style="--w:${color}"><div class="wrap"><span class="tag tag-of">Aviso oficial INMET</span>`
            + `<strong>${esc(w.event)}: ${esc(w.severity)}</strong><span>${when}</span>${link}</div></section>`;
    }).join('');
}

function renderOfficialForecast(ofc, id) {
    const names = { manha: 'Manhã', tarde: 'Tarde', noite: 'Noite' };
    const cap = (t) => t.charAt(0).toUpperCase() + t.slice(1);
    $('officialForecastTitle').textContent = `Próximos dias em ${ofc?.municipality || cityName(id)}`;
    if (!ofc?.days?.length) {
        $('officialForecast').innerHTML = '<p>Previsão oficial indisponível no momento.</p>';
        $('officialForecastMeta').textContent = '';
        return;
    }
    $('officialForecast').innerHTML = ofc.days.map((d) => {
        const [y, m, day] = d.date.split('-').map(Number);
        // O pt-BR do navegador escreve o dia da semana em minúscula ("ter., 15"): vira "Ter 15".
        const label = cap(new Date(y, m - 1, day).toLocaleDateString('pt-BR', { weekday: 'short', day: '2-digit' }).replace(/[.,]/g, ''));
        const temps = hasValue(d.temp_min) && hasValue(d.temp_max) ? `${num(d.temp_min, '', 0)} a ${num(d.temp_max, '°', 0)}` : '--';
        // Turnos seguidos com o mesmo texto viram um só: "Manhã e tarde: Muitas nuvens. Noite: Poucas nuvens".
        const groups = [];
        d.periods.forEach((p) => {
            const last = groups[groups.length - 1];
            if (last && last.summary === p.summary) last.names.push(names[p.period] || p.period);
            else groups.push({ summary: p.summary, names: [names[p.period] || p.period] });
        });
        const text = groups.length <= 1 ? (groups[0]?.summary || '--')
            : groups.map((g) => `${g.names.map((n, i) => (i ? n.toLowerCase() : n)).join(' e ')}: ${g.summary}`).join('. ');
        return `<div class="day"><strong>${esc(label)}</strong><span>${temps}</span><span>${esc(text)}</span></div>`;
    }).join('');
    $('officialForecastMeta').textContent = `Consultada em ${formatBRT(ofc.fetched_at)}.`;
}

/* ---------- 03. Risco ---------- */
async function loadRegionRisk(id) {
    const data = await getJSON(`/api/risk/${id}`);
    if (!isCurrent(id)) return;
    const hasScore = hasValue(data.score);
    $('riskTitle').textContent = `Risco climático: ${String(data.risk_level || 'sem dado').toLowerCase()}`;
    $('riskScore').textContent = hasScore ? num(data.score) : '--';
    $('riskUnit').hidden = !hasScore;
    $('riskDot').style.background = getRiskColor(hasScore ? data.risk_level : null); // Inconclusivo: cinza, nunca verde
    $('riskMeta').textContent = `Método ${data.method_version}, ${formatBRT(data.assessed_at)}${data.calculado_agora ? ' (calculado agora; agendador sem avaliação recente)' : ''}.`;

    const f = data.factors || {};
    if (!f.precipitacao_40pct) {
        // Sem composição, mostra o motivo.
        $('riskFactorsList').textContent = f.warning || 'Sem dados suficientes para calcular a composição do risco.';
        return;
    }
    const bar = (text, pts, max) => `<div class="factor"><span>${text}</span><b>${num(pts)} de ${max}</b><i style="--p:${Math.min(100, (pts / max) * 100)}%"></i></div>`;
    $('riskFactorsList').innerHTML =
        bar(`Chuva: ${num(f.precipitacao_40pct.acumulado_previsto_24h_mm, ' mm')} previstos em 24 h`, f.precipitacao_40pct.pontos, 40)
        + bar('Vulnerabilidade e histórico do local', f.vulnerabilidade_historico_35pct.pontos, 35)
        + bar(`Vento de até ${num(f.condicoes_complementares_25pct.vento_pico_kmh, ' km/h')} e umidade`, f.condicoes_complementares_25pct.pontos, 25);
}

/* ---------- 04. Rodovias ---------- */
let trafficTimestamp = null;

function trafficClass(status) {
    const s = (status || '').toLowerCase();
    if (s.includes('sem dado')) return 'status-nodata';
    if (/crític|suspensão|severo|alerta de alagamento/.test(s)) return 'status-crit';
    if (/atenção|restrição|lento/.test(s)) return 'status-warn';
    return 'status-ok';
}

async function loadTraffic() {
    const items = await getJSON('/api/traffic');
    $('trafficUpdateBanner').hidden = true;
    if (!items.length) {
        $('trafficTitle').textContent = 'Rodovias sem dado';
        $('trafficList').innerHTML = '<li>Nenhuma estimativa disponível.</li>';
        return;
    }
    trafficTimestamp = items[0].reported_at;
    const classes = items.map((t) => trafficClass(t.status));
    const alerts = classes.filter((c) => c === 'status-crit' || c === 'status-warn').length;
    const noData = classes.filter((c) => c === 'status-nodata').length;
    let title = 'Nenhum alerta previsto nas rodovias';
    if (alerts) title = `${alerts} de ${items.length} trechos com alerta na previsão`;
    else if (noData) title = noData === items.length ? 'Rodovias sem dado recente' : 'Parte das rodovias sem dado recente';
    $('trafficTitle').textContent = title;
    $('trafficList').innerHTML = items.map((t, i) => `<li class="road ${classes[i]}"><strong>${esc(t.highway)}</strong>`
        + `<span class="state"><span class="dot"></span>${esc(t.status)}</span><p>${esc(t.description)}</p></li>`).join('');
    $('trafficMeta').textContent = `Fonte: ${items[0].source}. Avaliação de ${formatBRT(trafficTimestamp)}.`;
}

// Só verifica se há avaliação nova; a lista muda quando a pessoa pede.
async function checkForTrafficUpdates() {
    const latest = (await getJSON('/api/traffic/check-update')).last_updated_at;
    if (latest && trafficTimestamp && latest !== trafficTimestamp) $('trafficUpdateBanner').hidden = false;
}

/* ---------- Energia ---------- */
let powerData = null;
const POWER_UI = {
    official_outage: ['#d62839', (d) => `Interrupção confirmada por ${d.official_bulletin?.source || 'fonte não informada'}`, () => ''],
    outage_reported: ['#d62839', (d) => `Falta de luz: ${d.reports_30m} relatos`, () => 'Relatos de moradores nos últimos 30 minutos.'],
    investigating: ['#f2c230', () => 'Relato isolado', (d) => `${d.reports_60m} relato(s) de moradores na última hora.`],
    restored: ['#2e9e6b', () => 'Luz restabelecida', (d) => d.label],
    stable: ['#2e9e6b', () => 'Sem relatos', () => 'Nenhum morador relatou falta de luz aqui na última hora.'],
};

async function loadPowerStatus(id) {
    const data = await getJSON(`/api/power/status/${id}`);
    if (isCurrent(id)) updatePowerUI(data);
}

function updatePowerUI(data) {
    powerData = data;
    const [color, title, desc] = POWER_UI[data.status] || [NO_DATA_COLOR, () => 'Sem informação', () => 'Não foi possível consultar os relatos.'];
    $('powerStatusDot').style.background = color;
    $('powerStatusBadge').textContent = title(data);
    $('powerStatusDesc').textContent = desc(data) || '';

    const down = ['outage_reported', 'investigating', 'official_outage'].includes(data.status);
    const out = $('btnReportPowerOutage');
    out.disabled = !data.user_can_report && data.cooldown_remaining > 0;
    out.textContent = out.disabled ? `Falta informada (${data.cooldown_remaining} min)` : down ? 'Continuo sem luz' : 'Relatar falta de luz';
    const back = $('btnReportPowerRestore');
    back.hidden = !down;
    back.disabled = !data.user_can_restore && data.restore_cooldown_remaining > 0;
    back.textContent = back.disabled ? `Retorno informado (${data.restore_cooldown_remaining} min)` : 'A luz voltou';

    const b = data.official_bulletin;
    $('powerOfficialBanner').hidden = !b;
    if (!b) return;
    $('powerOfficialSource').textContent = b.source || 'Fonte não informada';
    $('powerOfficialHeadline').textContent = b.headline;
    $('powerOfficialMeta').textContent = `Publicado em ${formatBRT(b.published_at)}${b.affected_customers ? `, cerca de ${num(b.affected_customers)} clientes atingidos` : ''}`;
}

const POWER_FORMS = {
    report: { title: 'Relatar falta de luz', text: 'Está faltando luz agora em', button: 'Confirmar falta de luz', can: 'user_can_report', left: 'cooldown_remaining' },
    restore: { title: 'A luz voltou', text: 'A luz já voltou em', button: 'Confirmar que voltou', can: 'user_can_restore', left: 'restore_cooldown_remaining' },
};
let powerForm = null;

function openPowerDialog(kind) {
    const cfg = POWER_FORMS[kind];
    powerForm = { kind, regionId: Number(regionSelect.value) };
    $('powerDialogTitle').textContent = cfg.title;
    $('powerDialogText').textContent = `${cfg.text} ${regionOption(powerForm.regionId).text.trim()}?`;
    $('btnPowerSubmit').textContent = cfg.button;
    $('powerComment').value = '';
    $('powerDialog').showModal();
}

async function submitPower(event) {
    event.preventDefault();
    const { kind, regionId } = powerForm;
    const cfg = POWER_FORMS[kind];
    $('btnPowerSubmit').disabled = true;
    try {
        const res = await fetch(`/api/power/${kind}`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ region_id: regionId, comment: $('powerComment').value }),
        });
        const data = await res.json();
        if (res.ok && data.success) {
            if (isCurrent(regionId)) updatePowerUI(data);
            toast(data.message);
        } else {
            toast(data.error || 'Não foi possível registrar. Tente de novo.');
            if (data.cooldown_remaining && powerData && isCurrent(regionId)) {
                updatePowerUI({ ...powerData, [cfg.can]: false, [cfg.left]: data.cooldown_remaining });
            }
        }
    } catch (err) {
        toast('Sem conexão com o servidor. Tente de novo em instantes.');
    } finally {
        $('btnPowerSubmit').disabled = false;
        $('powerDialog').close();
    }
}

function openBulletin() {
    const b = powerData?.official_bulletin;
    if (!b) return;
    $('bulletinSource').textContent = b.source || 'Fonte não informada';
    $('bulletinSeverity').textContent = { critico: 'Crítico', informativo: 'Informativo' }[b.severity] || 'Alerta';
    $('bulletinHeadline').textContent = b.headline;
    $('bulletinTime').textContent = `Publicado em ${formatBRT(b.published_at)}`;
    $('bulletinBody').textContent = b.body;
    $('bulletinAffected').hidden = !b.affected_customers;
    $('bulletinAffected').textContent = `Clientes sem fornecimento, segundo a fonte: ${num(b.affected_customers)}`;
    $('bulletinDialog').showModal();
}

/* ---------- Tabelas ---------- */
// No celular cada célula mostra o nome da coluna (data-l).
function fillTable(tbody, rows, empty) {
    const heads = [...tbody.closest('table').tHead.rows[0].cells].map((c) => c.textContent);
    tbody.innerHTML = rows.length
        ? rows.map((r) => `<tr>${r.map((v, i) => `<td data-l="${heads[i]}">${esc(v)}</td>`).join('')}</tr>`).join('')
        : `<tr><td colspan="${heads.length}">${esc(empty)}</td></tr>`;
}

/* ---------- 05. Alertas ---------- */
let alertsPage = 1;
async function fetchAlertsPage(page) {
    const data = await getJSON(`/api/alerts?page=${page}&per_page=5`);
    alertsPage = data.current_page;
    const situation = { registrado_painel: 'Registrado no painel', enviado_email: 'Enviado por e-mail' };
    fillTable($('alertsTableBody'), (data.alerts || []).map((a) => [a.triggered_at, a.region_name, a.rule_triggered, a.channel, situation[a.status] || a.status]), 'Nenhum alerta registrado.');
    $('alertsTotalCount').textContent = data.total === 1 ? '1 registro' : `${data.total} registros`;
    $('alertsPageInfo').textContent = `Página ${data.current_page} de ${Math.max(1, data.pages)}`;
    $('btnAlertsPrev').disabled = !data.has_prev;
    $('btnAlertsNext').disabled = !data.has_next;
}

/* ---------- 06. Clima mensal ---------- */
const MONTHS = ['Jan', 'Fev', 'Mar', 'Abr', 'Mai', 'Jun', 'Jul', 'Ago', 'Set', 'Out', 'Nov', 'Dez'];

function initClimateFilters() {
    const now = new Date();
    const year = now.getFullYear();
    $('climateMonthSelect').value = now.getMonth() + 1;
    let html = `<option value="${year}">${year}</option><option value="0">Só a média histórica</option>`;
    for (let y = year - 1; y >= 2000; y--) html += `<option value="${y}">${y}</option>`;
    $('climateYearSelect').innerHTML = html;
}

async function loadClimateHistory(id) {
    const month = $('climateMonthSelect').value;
    const year = $('climateYearSelect').value;
    const data = await getJSON(`/api/climate-history/${id}?month=${month}&year=${year}`);
    if (!isCurrent(id) || month !== $('climateMonthSelect').value || year !== $('climateYearSelect').value) return;
    const norm = data.month_normal;
    const rec = data.selected_record;
    const ext = data.extremes || {};
    const orNone = (v, unit) => (hasValue(v) ? num(v, unit) : 'sem dado');

    $('climateOutlook').textContent = `${data.region_name}: ${data.outlook_text}`;
    $('climNormRain').textContent = num(norm?.total_rain_mm, ' mm');
    $('climNormDays').textContent = norm ? `Média histórica, com cerca de ${norm.rainy_days} dias de chuva` : '';
    $('climRecRain').textContent = rec ? num(rec.total_rain_mm, ' mm') : '--';
    const anom = data.rain_anomaly_pct;
    $('climAnomalyRain').textContent = rec
        ? `${hasValue(anom) ? `${anom > 0 ? '+' : ''}${num(anom, '%')} em relação à média, ` : ''}${rec.rainy_days} dias de chuva`
        : 'Sem registro neste período';
    $('climNormTemp').textContent = num(norm?.avg_temp_c, ' °C');
    // max/min_temp_c = média dos extremos do mês; mean_* = média das máximas/mínimas diárias.
    $('climNormTempMeans').textContent = `Médias diárias: mín ${orNone(norm?.mean_min_temp_c, ' °C')}, máx ${orNone(norm?.mean_max_temp_c, ' °C')}`;
    $('climNormTempRange').textContent = `Extremos do mês (média dos anos): mín ${orNone(norm?.min_temp_c, ' °C')}, máx ${orNone(norm?.max_temp_c, ' °C')}`;
    $('climWettestYear').textContent = ext.wettest ? `${ext.wettest.year}, com ${num(ext.wettest.total_rain_mm, ' mm')}` : '--';
    $('climExtremesDetail').textContent = ext.driest ? `Mais seco: ${ext.driest.year}, com ${num(ext.driest.total_rain_mm, ' mm')}` : '';

    const inm = data.inmet_normal;
    $('climInmetNormal').hidden = !inm;
    if (inm) {
        $('climInmetNormal').innerHTML = `<span class="tag tag-of">Oficial INMET</span> Normal ${esc(inm.period)} da estação ${esc(inm.station_name)}, a ${num(inm.distance_km)} km: `
            + `chuva: ${orNone(inm.total_rain_mm, ' mm')}; dias com 1 mm ou mais: ${orNone(inm.rainy_days, '')}; temperatura média: ${orNone(inm.avg_temp_c, ' °C')}; `
            + `média das máximas: ${orNone(inm.mean_max_temp_c, ' °C')}; média das mínimas: ${orNone(inm.mean_min_temp_c, ' °C')}.`;
    }

    const pair = (canvas, labels, rows, isOn) => drawPair(canvas, labels,
        { label: 'Temperatura média', data: rows.map((r) => r.avg_temp_c), unit: ' °C', tick: '°', color: '--ch-temp' },
        { label: 'Chuva', data: rows.map((r) => r.total_rain_mm), unit: ' mm', tick: ' mm', weight: 2, color: rows.map((r) => (isOn(r) ? '--ch-rain' : '--ch-rain-off')), legend: '--ch-rain' },
        { text: '--ch-text', grid: '--ch-grid' });
    const normals = data.normals_annual || [];
    pair('chartAnnualNormals', normals.map((n) => MONTHS[n.month - 1]), normals, (n) => n.month === data.selected_month);
    const series = data.yearly_series_for_month || [];
    $('seriesTitle').textContent = `${$('climateMonthSelect').selectedOptions[0].text}, ano a ano`;
    pair('chartMonthlySeries', series.map((s) => s.year), series, (s) => s.year === data.selected_year);
}

/* ---------- 07. Eventos ---------- */
const OCC_STEP = 10;
let occurrences = [];
let occVisible = OCC_STEP;

// A reanálise é diária: a hora gravada nesses eventos é só preenchimento.
const occWhen = (o) => (o.source === 'Open-Meteo Archive' ? formatBRT(o.occurred_at).split(',')[0] : formatBRT(o.occurred_at));

function renderOccurrences() {
    $('occCount').textContent = occurrences.length === 1 ? '1 evento' : `${occurrences.length} eventos`;
    fillTable($('occTableBody'), occurrences.slice(0, occVisible).map((o) => [occWhen(o), o.region_name, o.event_type, o.severity || 'Não informada', o.description, `${o.source} (${o.reliability})`]), 'Nenhum evento encontrado com esses filtros.');
    $('btnOccMore').hidden = occurrences.length <= occVisible;
}

async function loadOccurrences() {
    const params = new URLSearchParams();
    [['region_id', 'occRegionFilter'], ['start_date', 'occStartDate'], ['end_date', 'occEndDate']]
        .forEach(([key, id]) => { if ($(id).value) params.set(key, $(id).value); });
    try {
        occurrences = await getJSON(`/api/occurrences?${params}`);
        occVisible = OCC_STEP;
        renderOccurrences();
    } catch (err) {
        $('occCount').textContent = '';
        $('btnOccMore').hidden = true;
        fillTable($('occTableBody'), [], 'Não foi possível buscar agora. Tente de novo.');
    }
}

/* ---------- Localização (só quando a pessoa clica) ---------- */
function locateByBrowserGPS() {
    const feedback = $('locFeedback');
    if (!navigator.geolocation) {
        feedback.textContent = 'Este navegador não informa a localização.';
        return;
    }
    feedback.textContent = 'Procurando sua localização…';
    $('btnLocateMe').disabled = true;
    navigator.geolocation.getCurrentPosition(
        (pos) => { $('btnLocateMe').disabled = false; selectClosestRegion(pos.coords); },
        (err) => {
            $('btnLocateMe').disabled = false;
            feedback.textContent = {
                1: 'O navegador não permitiu usar a localização.',
                2: 'Localização indisponível neste aparelho.',
                3: 'A localização demorou demais. Tente de novo.',
            }[err.code] || 'Não foi possível localizar.';
        },
        { enableHighAccuracy: true, timeout: 15000, maximumAge: 0 },
    );
}

function selectClosestRegion({ latitude, longitude, accuracy }) {
    const nearest = [...regionSelect.options]
        .map((o) => ({ id: o.value, name: o.text.trim(), km: getDistanceKm(latitude, longitude, Number(o.dataset.lat), Number(o.dataset.lon)) }))
        .reduce((a, b) => (b.km < a.km ? b : a));
    const margin = accuracy < 1000 ? `${Math.round(accuracy)} m` : num(accuracy / 1000, ' km');
    const rough = accuracy > 3000;
    selectRegion(nearest.id, true);

    $('diagLatLon').textContent = `${latitude.toFixed(5)}, ${longitude.toFixed(5)}`;
    $('diagAccuracy').textContent = `± ${margin}`;
    $('diagMethod').textContent = accuracy <= 250 ? 'Satélite ou Wi-Fi' : rough ? 'Endereço do provedor de internet' : 'Wi-Fi, com precisão média';
    $('diagClosest').textContent = `${nearest.name}, a ${num(nearest.km)} km`;
    $('gpsNote').innerHTML = rough
        ? `<p>A localização deste aparelho é imprecisa. Escolha seu bairro em ${esc(cityName(nearest.id))}:</p><div class="buttons">`
            + [...regionOption(nearest.id).parentElement.children].map((o) => `<button type="button" class="btn btn-line" data-region="${esc(o.value)}">${esc(placeName(o.value))}</button>`).join('') + '</div>'
        : '<p>Localização encontrada. Se o bairro não for o seu, troque na lista do topo.</p>';
    $('locFeedback').innerHTML = `Localidade mais próxima (± ${margin}). <button type="button">Ver detalhes</button>`;
    if (rough) $('gpsDialog').showModal();
}

/* ---------- Localidade e atualização ---------- */
function weatherFailed() {
    $('headline').textContent = 'Não foi possível atualizar a previsão';
    $('wxArt').hidden = true;
    $('staleNotice').hidden = false;
    $('staleNotice').textContent = 'Verifique a conexão e recarregue a página. Os valores abaixo podem ser antigos ou de outra localidade.';
}
function riskFailed() {
    $('riskTitle').textContent = 'Risco climático indisponível';
    $('riskScore').textContent = '--';
    $('riskUnit').hidden = true;
    $('riskDot').style.background = NO_DATA_COLOR;
    $('riskFactorsList').textContent = 'Não foi possível consultar agora.';
}

async function loadRegion(id) {
    const panels = [
        [loadRegionWeather, weatherFailed],
        [loadRegionRisk, riskFailed],
        [loadClimateHistory, () => { $('climateOutlook').textContent = 'Não foi possível atualizar o histórico.'; }],
        [loadPowerStatus, () => updatePowerUI({ status: 'unknown', user_can_report: true, user_can_restore: true })],
    ];
    await Promise.all(panels.map(([load, failed]) => load(id).catch((err) => {
        console.error(err);
        if (isCurrent(id)) failed();
    })));
}

function selectRegion(id, pan = false) {
    regionSelect.value = id;
    try { localStorage.setItem(REGION_KEY, String(id)); } catch (e) { /* navegação privada */ }
    const opt = regionOption(id);
    if (pan) map.panTo([Number(opt.dataset.lat), Number(opt.dataset.lon)]);
    renderMap();
    loadRegion(id);
}

function start() {
    // Região inicial: a última escolhida neste navegador ou o Centro de Rio Grande. Nunca por IP.
    let saved = null;
    try { saved = localStorage.getItem(REGION_KEY); } catch (e) { /* navegação privada */ }
    const initial = (saved && regionOption(saved)) || [...regionSelect.options].find((o) => o.text.trim() === 'Rio Grande (Centro)');
    if (initial) regionSelect.value = initial.value;

    const quiet = (promise) => promise.catch((err) => console.error(err));
    const showTraffic = () => loadTraffic().catch(() => { $('trafficList').innerHTML = '<li>Não foi possível carregar as rodovias.</li>'; });

    initMap();
    initClimateFilters();
    loadMapSummary();
    if (regionSelect.value) loadRegion(regionSelect.value);
    showTraffic();
    loadOccurrences();
    fetchAlertsPage(1).catch(() => fillTable($('alertsTableBody'), [], 'Não foi possível carregar os alertas.'));

    regionSelect.addEventListener('change', () => { $('locFeedback').textContent = ''; selectRegion(regionSelect.value, true); });
    $('btnLocateMe').addEventListener('click', locateByBrowserGPS);
    $('locFeedback').addEventListener('click', (e) => { if (e.target.matches('button')) $('gpsDialog').showModal(); });
    $('gpsNote').addEventListener('click', (e) => {
        if (!e.target.dataset.region) return;
        selectRegion(e.target.dataset.region, true);
        $('locFeedback').textContent = '';
        $('gpsDialog').close();
    });
    $('trafficUpdateBanner').addEventListener('click', showTraffic);
    $('btnReportPowerOutage').addEventListener('click', () => openPowerDialog('report'));
    $('btnReportPowerRestore').addEventListener('click', () => openPowerDialog('restore'));
    $('powerForm').addEventListener('submit', submitPower);
    $('btnBulletin').addEventListener('click', openBulletin);
    $('btnAlertsPrev').addEventListener('click', () => quiet(fetchAlertsPage(alertsPage - 1)));
    $('btnAlertsNext').addEventListener('click', () => quiet(fetchAlertsPage(alertsPage + 1)));
    ['climateMonthSelect', 'climateYearSelect'].forEach((id) => $(id).addEventListener('change', () => quiet(loadClimateHistory(regionSelect.value))));
    $('occForm').addEventListener('submit', (e) => { e.preventDefault(); loadOccurrences(); });
    // O evento "reset" chega antes de os campos serem limpos.
    $('occForm').addEventListener('reset', () => setTimeout(loadOccurrences));
    $('btnOccMore').addEventListener('click', () => { occVisible += OCC_STEP; renderOccurrences(); });

    // Atualização automática aos :21 e :51, depois da coleta (:00 e :30, com até 15 min de
    // atraso). Todas as abas consultam no mesmo minuto, para o banco poder dormir no resto
    // do tempo. O relógio é local: aba oculta não consulta nada até voltar a ser vista.
    const REFRESH_PERIOD_MS = 30 * 60 * 1000;
    const REFRESH_OFFSET_MS = 21 * 60 * 1000;
    const refreshSlot = () => Math.floor((Date.now() - REFRESH_OFFSET_MS) / REFRESH_PERIOD_MS);
    let lastRefreshSlot = refreshSlot();
    function refreshIfDue() {
        if (document.hidden || refreshSlot() === lastRefreshSlot) return;
        lastRefreshSlot = refreshSlot();
        if (regionSelect.value) loadRegion(regionSelect.value);
        loadMapSummary();
        quiet(fetchAlertsPage(1));
        quiet(checkForTrafficUpdates());
    }
    setInterval(refreshIfDue, 30000);
    document.addEventListener('visibilitychange', refreshIfDue);
}
start();
