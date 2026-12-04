"""
Copia o banco SQLite local para um Postgres vazio (ex.: Neon), criando as tabelas.

    python scripts/copy_to_postgres.py [caminho do .db]

O endereço do Postgres é pedido no terminal e não aparece na tela. O SQLite é aberto só para
leitura. Tudo é gravado numa única transação: se algo falhar, nenhum dado fica pela metade.
"""
import getpass
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Estado temporário do servidor, sem sentido em outro banco.
SKIPPED_TABLES = {"job_runs", "rate_limit_hits"}
BATCH = 1000


def main() -> int:
    source = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "instance" / "climae_zonasul.db"
    if not source.is_file():
        print(f"Banco não encontrado: {source}")
        return 1
    url = os.getenv("TARGET_DATABASE_URL") or getpass.getpass("Cole o endereço do Postgres e tecle Enter: ")
    url = url.strip().strip("'\"")
    if not url.startswith(("postgres://", "postgresql://")):
        print("Endereço inválido: deve começar com postgresql://")
        return 1
    os.environ["DATABASE_URL"] = url  # antes de importar o app, que lê a configuração na importação

    from sqlalchemy import create_engine, func, select, text
    from app import create_app
    from app.db_schema import ensure_schema
    from app.models import Region, db

    sqlite = create_engine(f"sqlite:///file:{source.resolve().as_posix()}?mode=ro&uri=true")
    with create_app().app_context():
        ensure_schema()
        if Region.query.count():
            print("O Postgres já tem dados. Nada foi copiado.")
            return 1
        db.session.remove()
        with sqlite.connect() as src, db.engine.begin() as dst:
            for table in db.metadata.sorted_tables:
                if table.name in SKIPPED_TABLES:
                    continue
                rows = [dict(row._mapping) for row in src.execute(select(table))]
                for start in range(0, len(rows), BATCH):
                    dst.execute(table.insert(), rows[start:start + BATCH])
                if rows:
                    # Os ids vieram prontos: sem isto, a próxima gravação repetiria um id existente.
                    dst.execute(text(f"SELECT setval(pg_get_serial_sequence('{table.name}', 'id'), "
                                     f"(SELECT max(id) FROM {table.name}))"))
                copied = dst.execute(select(func.count()).select_from(table)).scalar()
                if copied != len(rows):
                    raise RuntimeError(f"{table.name}: {copied} linhas no Postgres, {len(rows)} no SQLite")
                print(f"  {table.name}: {copied}")
    print("Cópia concluída.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
