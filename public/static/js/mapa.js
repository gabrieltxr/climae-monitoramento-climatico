// Mapa da região: 8 cidades até o zoom 10; bairros a partir do 11.
let map = null;
let markersLayer = null;
let thermalOverlay = null;
let activeMapLayer = 'risk'; // 'risk' | 'wind' | 'thermal'
let mapData = [];

// O motor gera "Baixo", "Moderado", "Alto", "Muito alto", com ou sem " (Provisório)",
// e "Inconclusivo (...)". Sem avaliação recente a API manda null → "Sem dado" (cinza).
function riskBaseLevel(level) {
    const l = (level || '').toLowerCase();
    if (l.startsWith('muito alto')) return 'Muito alto';
    if (l.startsWith('alto')) return 'Alto';
    if (l.startsWith('moderado')) return 'Moderado';
    if (l.startsWith('baixo')) return 'Baixo';
    return null;
}
const RISK = { 'Baixo': ['#2e9e6b', 1], 'Moderado': ['#f2c230', 2], 'Alto': ['#f0802b', 3], 'Muito alto': ['#d62839', 4] };
const NO_DATA_COLOR = '#69729a';
const riskRank = (level) => RISK[riskBaseLevel(level)]?.[1] ?? 0;
const getRiskColor = (level) => RISK[riskBaseLevel(level)]?.[0] ?? NO_DATA_COLOR;

function degreesToCardinal(deg) {
    if (!hasValue(deg)) return '';
    return ['N', 'NE', 'L', 'SE', 'S', 'SO', 'O', 'NO'][Math.round((((deg % 360) + 360) % 360) / 45) % 8];
}
const windColor = (s) => (s >= 45 ? '#d62839' : s >= 25 ? '#f2c230' : '#b9dcff');

function getDistanceKm(lat1, lon1, lat2, lon2) {
    const rad = Math.PI / 180;
    const a = Math.sin((lat2 - lat1) * rad / 2) ** 2
        + Math.cos(lat1 * rad) * Math.cos(lat2 * rad) * Math.sin((lon2 - lon1) * rad / 2) ** 2;
    return 6371 * 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
}

// Temperatura estimada interpolada entre as localidades (ponderada pela distância).
function makeThermalOverlay() {
    const COLD = [47, 111, 224], MID = [243, 241, 234], HOT = [232, 102, 42];
    const mix = (a, b, k) => a.map((v, i) => Math.round(v + (b[i] - v) * k));
    const Overlay = L.Layer.extend({
        onAdd(m) {
            this._canvas = L.DomUtil.create('canvas', 'leaflet-layer');
            this._canvas.style.pointerEvents = 'none';
            m.getPanes().overlayPane.appendChild(this._canvas);
            m.on('moveend zoomend resize', this.redraw, this);
            this.redraw();
        },
        onRemove(m) {
            this._canvas.remove();
            m.off('moveend zoomend resize', this.redraw, this);
        },
        redraw() {
            if (!this._map) return;
            const size = this._map.getSize();
            L.DomUtil.setPosition(this._canvas, this._map.containerPointToLayerPoint([0, 0]));
            this._canvas.width = size.x;
            this._canvas.height = size.y;
            const pts = mapData.filter((p) => hasValue(p.temperature_c)).map((p) => {
                const { x, y } = this._map.latLngToContainerPoint([p.latitude, p.longitude]);
                return { x, y, t: p.temperature_c };
            });
            if (!pts.length || !size.x || !size.y) return;
            const temps = pts.map((p) => p.t);
            const min = Math.min(...temps) - 0.8;
            const span = Math.max(Math.max(...temps) + 0.8 - min, 4);
            const scale = 6, radius = 190;
            const off = document.createElement('canvas');
            off.width = Math.ceil(size.x / scale);
            off.height = Math.ceil(size.y / scale);
            const ctx = off.getContext('2d');
            const img = ctx.createImageData(off.width, off.height);
            for (let py = 0; py < off.height; py++) {
                for (let px = 0; px < off.width; px++) {
                    let weights = 0, sum = 0, nearest = Infinity;
                    for (const p of pts) {
                        const d2 = (px * scale - p.x) ** 2 + (py * scale - p.y) ** 2 + 80;
                        if (d2 < nearest) nearest = d2;
                        weights += 1 / d2;
                        sum += p.t / d2;
                    }
                    const dist = Math.sqrt(nearest);
                    if (dist > radius) continue;
                    const k = Math.max(0, Math.min(1, (sum / weights - min) / span));
                    const rgb = k < 0.5 ? mix(COLD, MID, k * 2) : mix(MID, HOT, k * 2 - 1);
                    img.data.set([...rgb, Math.round((1 - (dist / radius) ** 2.2) * 165)], (py * off.width + px) * 4);
                }
            }
            ctx.putImageData(img, 0, 0);
            this._canvas.getContext('2d').drawImage(off, 0, 0, size.x, size.y);
        },
    });
    return new Overlay();
}

function initMap() {
    map = L.map('map', { zoomSnap: 0.5, scrollWheelZoom: false }).setView([-32.4, -52.4], 8);
    map.attributionControl.setPrefix(false);
    // A roda do mouse só dá zoom depois de um clique no mapa, para não prender a rolagem da página.
    map.on('click popupopen', () => map.scrollWheelZoom.enable());
    map.on('mouseout', () => map.scrollWheelZoom.disable());

    // A chave vem do .env (CARTO_BASEMAPS_KEY); sem ela a CARTO devolve tiles "API KEY REQUIRED".
    const keyParam = cartoKey ? `?key=${encodeURIComponent(cartoKey)}` : '';
    // Fundo claro de dia, escuro à noite (tema.js).
    const tileUrl = () => {
        const style = document.documentElement.dataset.theme === 'dark' ? 'dark_nolabels' : 'voyager_nolabels';
        return `https://{s}.basemaps.cartocdn.com/rastertiles/${style}/{z}/{x}/{y}.png${keyParam}`;
    };
    const tiles = L.tileLayer(tileUrl(), {
        maxZoom: 19,
        subdomains: 'abcd',
        attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> &copy; <a href="https://carto.com/attributions">CARTO</a>',
    }).addTo(map);
    document.addEventListener('climae:theme', () => tiles.setUrl(tileUrl()));

    markersLayer = L.layerGroup().addTo(map);
    thermalOverlay = makeThermalOverlay();
    map.on('zoomend', renderMap);

    document.querySelectorAll('[data-layer]').forEach((btn) => btn.addEventListener('click', () => setMapLayer(btn.dataset.layer)));
    setMapLayer('risk');
}

const LEGENDS = {
    risk: [...Object.entries(RISK).map(([name, [color]]) => [color, name]), [NO_DATA_COLOR, 'Sem dado']],
    wind: [['#b9dcff', 'Fraco, até 25 km/h'], ['#f2c230', 'Moderado, 25 a 45 km/h'], ['#d62839', 'Forte, acima de 45 km/h']],
};

function setMapLayer(layer) {
    activeMapLayer = layer;
    document.querySelectorAll('[data-layer]').forEach((b) => b.setAttribute('aria-pressed', b.dataset.layer === layer));
    $('mapLegend').innerHTML = layer === 'thermal'
        ? '<span>Mais frio<span class="ramp"></span>Mais quente</span>'
        : LEGENDS[layer].map(([c, t]) => `<span><span class="dot" style="background:${c}"></span>${t}</span>`).join('');
    map.closePopup();
    if (layer === 'thermal') thermalOverlay.addTo(map);
    else thermalOverlay.remove();
    renderMap();
}

// Resume os bairros de uma cidade: temperatura média, vento médio (vetorial) e o maior risco.
function summarizeCity(name, items) {
    const avg = (list) => (list.length ? list.reduce((a, b) => a + b, 0) / list.length : null);
    const winds = items.filter((i) => hasValue(i.wind_speed));
    const vectors = winds.filter((i) => hasValue(i.wind_direction));
    const component = (fn) => vectors.reduce((s, i) => s + i.wind_speed * fn(i.wind_direction * Math.PI / 180), 0);
    const worst = items.reduce((a, b) => ((riskRank(b.risk_level) - riskRank(a.risk_level) || (b.risk_score ?? -1) - (a.risk_score ?? -1)) > 0 ? b : a));
    return {
        name,
        latitude: avg(items.map((i) => i.latitude)),
        longitude: avg(items.map((i) => i.longitude)),
        temperature_c: avg(items.map((i) => i.temperature_c).filter(hasValue)),
        wind_speed: avg(winds.map((i) => i.wind_speed)),
        wind_direction: vectors.length ? (Math.atan2(component(Math.sin), component(Math.cos)) * 180 / Math.PI + 360) % 360 : null,
        risk_level: worst.risk_level,
        risk_score: worst.risk_score,
    };
}

// Valor do ponto na camada ativa; sem dado recente aparece "--", nunca zero.
function markFor(p) {
    if (activeMapLayer === 'risk') {
        return {
            text: num(p.risk_score),
            color: getRiskColor(p.risk_level),
            white: ['Muito alto', null].includes(riskBaseLevel(p.risk_level)),
            value: p.risk_level + (hasValue(p.risk_score) ? ` (${num(p.risk_score)} pontos)` : ''),
            name: 'Risco',
        };
    }
    if (activeMapLayer === 'wind') {
        if (!hasValue(p.wind_speed)) return { text: '--', color: '#fff', value: 'sem dado recente', name: 'Vento' };
        const arrow = hasValue(p.wind_direction)
            ? `<svg width="13" height="13" viewBox="-9 -9 18 18" aria-hidden="true" style="transform:rotate(${(p.wind_direction + 180) % 360}deg)"><path d="M0-9 6 8 0 4-6 8Z" fill="currentColor"/></svg> ` : '';
        return {
            text: `<span>${arrow}${num(p.wind_speed, '', 0)}</span>`,
            color: windColor(p.wind_speed),
            white: p.wind_speed >= 45,
            value: `${num(p.wind_speed, ' km/h', 0)} ${degreesToCardinal(p.wind_direction)}`,
            name: 'Vento',
        };
    }
    return { text: hasValue(p.temperature_c) ? num(p.temperature_c, '°', 0) : '--', color: '#fff', value: num(p.temperature_c, ' °C'), name: 'Temperatura' };
}

function addPin(p, { selected, label, mini, left, onClick }) {
    const m = markFor(p);
    const classes = ['pin', selected && 'sel', mini && 'mini', left && 'left'].filter(Boolean).join(' ');
    const html = `<div class="${classes}"><span class="mark" style="--c:${m.color}${m.white ? ';--t:#fff' : ''}">${m.text}</span>${label ? `<b>${esc(p.name)}</b>` : ''}</div>`;
    const marker = L.marker([p.latitude, p.longitude], {
        icon: L.divIcon({ html, className: '', iconSize: [0, 0] }),
        zIndexOffset: selected ? 1000 : 0,
    });
    marker.bindTooltip(`<strong>${esc(p.name)}</strong><br>${m.name}: ${esc(m.value)}`, { direction: 'top', offset: [0, -16] });
    marker.on('click', onClick);
    marker.addTo(markersLayer);
    marker.getElement()?.setAttribute('aria-label', `${p.name}. ${m.name}: ${m.value}`);
}

// A janela fica no mapa, não no marcador: trocar a localidade redesenha os marcadores.
function openPopup(p, html) {
    L.popup({ offset: [0, -12], maxWidth: 290 }).setLatLng([p.latitude, p.longitude]).setContent(html).openOn(map);
}

function renderMap() {
    if (!markersLayer) return;
    markersLayer.clearLayers();
    if (activeMapLayer === 'thermal') thermalOverlay.redraw();
    const zoom = map.getZoom();
    const selected = mapData.find((i) => String(i.region_id) === $('regionSelect').value);

    if (zoom < 11) {
        const cities = {};
        mapData.forEach((i) => (cities[i.municipality] ??= []).push(i));
        Object.entries(cities).forEach(([name, items]) => {
            const city = summarizeCity(name, items);
            const isSelected = selected?.municipality === name;
            addPin(city, {
                selected: isSelected,
                label: isSelected || map.getSize().x > 600,
                left: !['São José do Norte', 'São Lourenço do Sul'].includes(name),
                onClick: () => {
                    const center = items.find((i) => i.name.includes('(Centro)')) || items[0];
                    if (!isSelected) selectRegion(center.region_id);
                    const list = items.map((i) => `<li><span>${esc(placeName(i.region_id))}</span><b>${esc(markFor(i).value)}</b></li>`).join('');
                    const m = markFor(city);
                    openPopup(city, `<strong>${esc(name)}</strong><br>${m.name}: ${esc(m.value)}<ul>${list}</ul>`);
                },
            });
        });
        return;
    }

    // Bairros: o nome aparece aos poucos conforme o zoom, para os rótulos não se sobreporem.
    mapData.forEach((i) => {
        const isSelected = i === selected;
        const dist = selected ? getDistanceKm(selected.latitude, selected.longitude, i.latitude, i.longitude) : 0;
        const label = isSelected || zoom >= 14
            || (zoom >= 13 && (dist <= 22 || i.municipality === selected?.municipality))
            || (zoom >= 12 && dist <= 8);
        addPin({ ...i, name: placeName(i.region_id) }, {
            selected: isSelected,
            mini: !isSelected,
            label,
            onClick: () => {
                if (!isSelected) selectRegion(i.region_id);
                openPopup(i, `<strong>${esc(i.name)}</strong><p>Temperatura: ${num(i.temperature_c, ' °C')}<br>Umidade: ${num(i.humidity_percent, '%', 0)}<br>`
                    + `Vento: ${num(i.wind_speed, ' km/h')} ${degreesToCardinal(i.wind_direction)}<br>Chuva em 24 h: ${num(i.rain_next_24h_mm, ' mm')}<br>`
                    + `Risco: ${esc(i.risk_level)} (${num(i.risk_score)})</p>`);
            },
        });
    });
}

async function loadMapSummary() {
    try {
        const data = await getJSON('/api/weather-summary');
        const first = !mapData.length;
        mapData = data.regions || [];
        mapData.forEach((i) => { i.risk_level = i.risk_level ?? 'Sem dado'; });
        if (first && mapData.length) map.fitBounds(mapData.map((i) => [i.latitude, i.longitude]), { padding: [30, 30], animate: false });
        renderMap();
    } catch (err) {
        console.error('Mapa:', err);
    }
}
