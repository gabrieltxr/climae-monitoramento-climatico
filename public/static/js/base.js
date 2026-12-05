// Funções usadas pela página principal e pela de boletins.
const $ = (id) => document.getElementById(id);

// Todo texto vindo da API passa por aqui antes de entrar em innerHTML.
const esc = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);

const hasValue = (v) => v !== null && v !== undefined;

function num(v, unit = '', digits = 1) {
    if (!hasValue(v)) return '--';
    return Number(v).toLocaleString('pt-BR', { maximumFractionDigits: digits }) + unit;
}

// Datas da API em UTC, mostradas no horário de Brasília.
function parseUTC(iso) {
    let s = String(iso);
    if (!s.endsWith('Z') && !s.includes('+') && !s.slice(10).includes('-')) s += 'Z';
    return new Date(s);
}
function formatBRT(iso, onlyHour = false) {
    if (!iso) return '--';
    const opts = onlyHour ? { hour: '2-digit', minute: '2-digit' } : { dateStyle: 'short', timeStyle: 'short' };
    return parseUTC(iso).toLocaleString('pt-BR', { timeZone: 'America/Sao_Paulo', ...opts });
}

async function getJSON(url) {
    const res = await fetch(url);
    if (!res.ok) throw new Error(`${url}: ${res.status}`);
    return res.json();
}

let toastTimer;
function toast(message) {
    $('toast').textContent = message;
    $('toast').hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { $('toast').hidden = true; }, 7000);
}

document.querySelectorAll('dialog').forEach((d) => {
    d.addEventListener('click', (e) => { if (e.target === d || e.target.closest('[data-close]')) d.close(); });
});
