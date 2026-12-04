"""
Entrada para hospedagem (Vercel e servidores WSGI). Não inicia o agendador: a coleta é
chamada pelos schedules do vercel.json em /api/cron/*. Localmente, use `python run.py`.
"""
from app import create_app
from app.config import INSECURE_SECRET_KEYS

app = create_app()

if str(app.config.get("SECRET_KEY") or "").strip() in INSECURE_SECRET_KEYS:
    raise RuntimeError("SECRET_KEY vazia ou pública: defina uma chave própria no ambiente "
                       "(o anonimato dos relatos de energia depende dela).")
