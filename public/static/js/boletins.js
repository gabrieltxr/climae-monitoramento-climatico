// O token só existe no campo e no cabeçalho do envio. Nunca vai para a URL, cookie ou localStorage.
const form = $('bulletinForm');
const clearToken = () => { $('fToken').value = ''; };

async function loadRecent() {
    try {
        const list = await getJSON('/api/power/bulletins?limit=5');
        $('recentBulletins').innerHTML = list.length
            ? list.map((b) => `<li><strong>${esc(b.headline)}</strong><br>${esc(b.municipality)}, ${esc(b.source || 'fonte não informada')}<br><span class="small">${formatBRT(b.published_at)}</span></li>`).join('')
            : '<li>Nenhum boletim publicado.</li>';
    } catch (err) {
        $('recentBulletins').innerHTML = '<li>Não foi possível carregar.</li>';
    }
}

form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const token = $('fToken').value.trim();
    clearToken();
    const message = $('formMessage');
    message.textContent = 'Publicando…';
    $('btnPublish').disabled = true;
    try {
        const res = await fetch('/api/power/bulletins', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-Admin-Token': token },
            body: JSON.stringify({
                municipality: $('fMunicipality').value,
                source: $('fSource').value,
                headline: $('fHeadline').value,
                body: $('fBody').value,
                affected_customers: $('fAffected').value ? Number($('fAffected').value) : null,
                severity: $('fSeverity').value,
            }),
        });
        if (res.status === 201) {
            form.reset();
            message.textContent = 'Boletim publicado.';
            loadRecent();
        } else if (res.status === 403) {
            message.textContent = 'Token recusado. Nada foi publicado.';
        } else {
            message.textContent = (await res.json()).error || 'O servidor recusou o boletim.';
        }
    } catch (err) {
        message.textContent = 'Não houve resposta do servidor. Confira a lista de boletins antes de tentar de novo.';
        loadRecent();
    } finally {
        $('btnPublish').disabled = false;
    }
});

window.addEventListener('pagehide', clearToken);
$('btnPublish').disabled = false;
loadRecent();
