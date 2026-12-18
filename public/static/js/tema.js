// Tema pelo sol: claro de dia, escuro à noite. Carregado no <head> sem defer, para a página já abrir na cor certa.
// Usa o centro da Zona Sul do RS: entre as localidades, o pôr do sol varia poucos minutos.
(() => {
    const LAT = -32.0;
    const LON = -52.4;
    const THEME_COLOR = { light: '#2740d6', dark: '#18246f' };

    // Mesma aproximação da NOAA usada no servidor (app/services/current_conditions.py, is_daytime).
    function isDaytime(when) {
        const start = Date.UTC(when.getUTCFullYear(), 0, 1);
        const dayOfYear = Math.floor((when - start) / 86400000) + 1;
        const hours = when.getUTCHours() + when.getUTCMinutes() / 60;
        const g = (2 * Math.PI / 365) * (dayOfYear - 1 + (hours - 12) / 24);
        const decl = 0.006918 - 0.399912 * Math.cos(g) + 0.070257 * Math.sin(g) - 0.006758 * Math.cos(2 * g)
            + 0.000907 * Math.sin(2 * g) - 0.002697 * Math.cos(3 * g) + 0.00148 * Math.sin(3 * g);
        const eqTime = 229.18 * (0.000075 + 0.001868 * Math.cos(g) - 0.032077 * Math.sin(g)
            - 0.014615 * Math.cos(2 * g) - 0.040849 * Math.sin(2 * g));
        const hourAngle = ((hours * 60 + eqTime + 4 * LON) / 4 - 180) * Math.PI / 180;
        const phi = LAT * Math.PI / 180;
        const sinElev = Math.sin(phi) * Math.sin(decl) + Math.cos(phi) * Math.cos(decl) * Math.cos(hourAngle);
        return sinElev > Math.sin(-0.833 * Math.PI / 180);
    }

    function apply() {
        const theme = isDaytime(new Date()) ? 'light' : 'dark';
        const root = document.documentElement;
        if (root.dataset.theme === theme) return;
        root.dataset.theme = theme;
        document.querySelector('meta[name="theme-color"]')?.setAttribute('content', THEME_COLOR[theme]);
        // Gráficos e mapa escutam este evento para trocar as próprias cores.
        document.dispatchEvent(new CustomEvent('climae:theme', { detail: theme }));
    }

    apply();
    setInterval(apply, 60000);
    document.addEventListener('visibilitychange', () => { if (!document.hidden) apply(); });
})();
