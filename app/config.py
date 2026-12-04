import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent

# Chaves públicas (padrão do código e exemplo do .env.example). A SECRET_KEY é o sal do
# hash anônimo dos relatos de energia: com uma chave conhecida, o hash de qualquer IP
# pode ser recalculado e o anonimato se perde.
INSECURE_SECRET_KEYS = {"", "dev-secret-key", "chave-secreta-desenvolvimento-mvp"}

class Config:
    SECRET_KEY = os.getenv("SECRET_KEY", "dev-secret-key")
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    # Aponta para instance/climae_zonasul.db como padrão oficial
    _default_db = f"sqlite:///{(BASE_DIR / 'instance' / 'climae_zonasul.db').as_posix()}"
    _db_url = os.getenv("DATABASE_URL", _default_db)

    # "postgres://" é o formato antigo, ainda usado por alguns provedores; o SQLAlchemy o recusa.
    if _db_url.startswith(("postgres://", "postgresql://")):
        _db_url = "postgresql+psycopg2://" + _db_url.split("://", 1)[1]
    elif _db_url in ("sqlite:///instance/climae_zonasul.db", "sqlite:///climae_zonasul.db"):
        _db_url = _default_db

    SQLALCHEMY_DATABASE_URI = _db_url
    # Banco na nuvem derruba conexões paradas: pool_pre_ping testa a conexão antes de usar.
    # values_plus_batch envia UPDATEs em lote (o padrão faz uma ida ao banco por linha).
    SQLALCHEMY_ENGINE_OPTIONS = (
        {"pool_pre_ping": True, "executemany_mode": "values_plus_batch"}
        if _db_url.startswith("postgresql+psycopg2") else {}
    )

    # Chave do mapa de fundo (CARTO Basemaps). Vai para o navegador de todo visitante:
    # proteja-a restringindo os domínios no painel da CARTO, não escondendo-a.
    CARTO_BASEMAPS_KEY = os.getenv("CARTO_BASEMAPS_KEY", "").strip()
