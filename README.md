# CLIMAE — Sistema de Monitoramento Climático da Zona Sul do RS

[![Python Version](https://img.shields.io/badge/python-3.13-blue.svg)](https://www.python.org/)
[![Framework](https://img.shields.io/badge/framework-Flask-lightgrey.svg)](https://flask.palletsprojects.com/)
[![Database](https://img.shields.io/badge/database-SQLite%20%7C%20Postgres-green.svg)](https://www.postgresql.org/)
[![Deploy](https://img.shields.io/badge/deploy-Vercel-black.svg)](https://climae-omega.vercel.app)
[![License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

Aplicação web modular em Python (Flask) desenvolvida para monitoramento meteorológico baseado em modelos numéricos, avaliação contínua de risco geoespacial, condição estimada de corredores viários e análise climatológica histórica para **56 regiões e bairros distribuídos em 8 municípios da Zona Sul do Rio Grande do Sul**.

**No ar:** <https://climae-omega.vercel.app> (Vercel + Postgres no Neon; ver seção 4, "Coleta por HTTP").

> **Sobre os dados meteorológicos:** as condições "atuais" e das últimas 12 horas do
> painel são **estimativas dos modelos** (ECMWF, GFS e o Best Match do Open-Meteo, que a
> página cita como ICON), não leituras de pluviômetro ou anemômetro. Com um token do INMET
> configurado, o painel também mostra a medição da estação automática mais próxima
> (até 30 km) e os alertas das últimas 12h passam a usar o dado medido (ver seção 3).

---

## 1. O que a página mostra

Uma página por localidade, escolhida na lista do topo, no mapa ou pelo botão **Perto de mim**
(geolocalização do navegador; nada é enviado a serviços de terceiros). As seções abaixo seguem
a ordem da página.

### Condições agora e próximas 24 horas (modelos numéricos)
* **Consenso Multi-Modelo:** Coleta sincronizada dos modelos **Best Match**, **ECMWF IFS 0.25°** e **GFS Seamless** via Open-Meteo API.
* **Métricas Principais:** Temperatura, sensação térmica, umidade relativa, pressão, ponto de orvalho, velocidade e direção do vento (10m), precipitação acumulada e probabilidade de chuva.
* **Tendência Horária:** gráfico de temperatura e chance de chuva nas próximas 24 horas.
* **Atualização Automática:** a cada 30 minutos, pelo APScheduler (`python run.py` ou `scripts/run_scheduler.py`) ou pelos agendamentos do `vercel.json` no site publicado.

### Avisos e previsão oficiais do INMET
* **Avisos meteorológicos** ativos que atingem o município aparecem no topo, separados dos alertas do CLIMAE.
* **Próximos dias:** previsão oficial de 5 dias do município (texto, mínima/máxima, umidade e vento).
* Nenhum dos dois entra no índice de risco nem nos alertas (detalhes na seção 3).

### Mapa da região
* **Visualização Cartográfica:** Leaflet com a base clara Voyager da CARTO.
* **3 Camadas Dinâmicas:**
  1. **Riscos & Condições:** Severidade e classificação por cor de cada localidade.
  2. **Vetores de Vento:** Setas orientadas reais com velocidade em km/h e cálculo vetorial cartesiano ($u, v$).
  3. **Massas de Ar (Térmica):** Gradiente térmico contínuo com sensação e umidade.
* **Cidades e bairros:** de longe, o mapa mostra um ponto por município; ao aproximar (zoom 11 ou mais), mostra os bairros. Tocar num ponto troca a localidade da página.
* **Persistência de Região:** a localidade escolhida fica só no navegador (`localStorage`). A página é a mesma para todos os visitantes e pode ficar no cache do CDN.

### Risco climático — índice dinâmico (`v0.3-dinamico`)
* Pontuação explicável de 0 a 100 pontos calculada por motor probabilístico ponderado.
* **Pesos Analíticos:**
  * **Precipitação e Saturação (40% / máx. 40 pts):** Volume acumulado/previsto em 24h e probabilidade de tempestade.
  * **Histórico e Vulnerabilidade Local (35% / máx. 35 pts):** Densidade de ocorrências históricas na região com baseline calibrado.
  * **Condições Complementares (25% / máx. 25 pts):** Pico de vento (até 21 pts) e umidade relativa crítica (até 4 pts).
* **Sem trânsito no cálculo (desde a `v0.3`):** a condição dos corredores (seção Rodovias) é estimada a partir da mesma previsão de chuva e vento; somá-la contava o clima duas vezes. Avaliações gravadas antes guardam `v0.2-dinamico` em `method_version`.
* **Faixas de Severidade:** `0–24` Baixo | `25–49` Moderado | `50–74` Alto | `75–100` Muito Alto.
* **Dados velhos não viram "Baixo":** a estimativa "atual" só entra se tiver até `CURRENT_OBS_MAX_AGE_MINUTES` (padrão 90, no `.env`). Com a coleta parada e sem previsão para as próximas horas, o risco fica `Inconclusivo`. O mapa mostra "--", o topo da página avisa "Dados desatualizados" e os corredores da seção Rodovias ficam "Sem dado recente" quando a última avaliação passa desse limite.

### Rodovias — condição estimada
* **Não é dado de trânsito:** nenhuma informação vem da PRF, Ecosul, DNIT, DAER ou da travessia. Para cada corredor, o CLIMAE compara a chuva (última hora e próximas 24h) e o vento previstos nos municípios atravessados com limiares próprios do trecho, e descreve o que a previsão indica (chuva na pista, alagamento, vento na balsa, neblina).
* 7 corredores: **BR-116**, **BR-392**, **BR-471**, **BR-293**, **ERS-734** (Rio Grande ↔ Cassino), **ERS-265** e a **travessia Rio Grande ↔ São José do Norte**. Trechos fora dos 8 municípios do catálogo (Capão do Leão, Piratini) não têm dado próprio: entram só pelos municípios do catálogo.
* Não entra no índice de risco (ver Risco climático).

### Faltou luz por aí? (energia elétrica)
* **Relatos de moradores:** botões **Relatar falta de luz** e **A luz voltou**. O visitante é identificado só por um hash HMAC do IP e do navegador, com a `SECRET_KEY` como sal; o IP não é guardado.
* **Status da localidade:** 1 relato nos últimos 30 min (ou 2 na última hora) = "Relato Isolado"; 3 ou mais em 30 min = "Falta de Luz Reportada por Moradores".
* **"A luz voltou" exige consenso:** os relatos de queda só deixam de contar com 2 confirmações de IPs diferentes em 45 min.
* **Contra abuso:** no máximo 2 relatos de falta de luz por IP e região a cada 30 min (abaixo dos 3 que mudam o status) e 30 envios de energia por IP a cada 10 min. Os limites ficam no banco, então valem também no Vercel.
* **Boletins oficiais:** um comunicado publicado em `/boletins` (ver seção 4) aparece no painel e, acima de 500 clientes afetados, vira "Interrupção de Energia Confirmada por {fonte}".

### Alertas do CLIMAE
* Geração automatizada de alertas operacionais para:
  * Chuva Intensa ($\ge$ 25 mm/24h)
  * Vendaval e Rajadas Fortes ($\ge$ 55 km/h)
  * Índice de Risco Crítico ($\ge$ 50 pts)
* **Paginação Server-Side:** Navegação fluida e eficiente na tabela de eventos.
* **Sem alertas repetidos:** a mesma regra não dispara de novo na mesma região antes de 12 horas (`ALERT_REPEAT_HOURS` no `.env`); um evento longo é relembrado no máximo a cada 12h.

### O clima de cada mês — histórico ERA5 e normais
* **100% de Cobertura das 56 Regiões:** Mais de **18.700 registros consolidados**.
* **Série Histórica Contínua:** Dados mensais de **2000 a 2026** obtidos via reanálise global ERA5 (Open-Meteo Archive).
* **Normais Climatológicas:** Médias históricas dos 12 meses do ano para comparação de desvios e anomalias de temperatura (°C) e precipitação (mm).
* **Projeção Sazonal:** Diagnóstico automático comparando o mês corrente com o padrão histórico da localidade.
* **Faixa de temperatura da normal:** duas linhas. *Médias diárias* = média das máximas e das mínimas de cada dia (a faixa típica do dia, comparável à normal do INMET). *Extremos do mês (média dos anos)* = média, ao longo dos anos, da maior máxima e da menor mínima de cada mês — não é recorde. O ERA5 suaviza os extremos em 1 a 3,6 °C frente às estações (ver `scripts/validate_era5_bdmep.py`). As médias diárias ficam "sem dado" até o histórico ser preenchido por `scripts/backfill_daily_temp_means.py`.
* **Normal oficial INMET 1991–2020 (referência):** para o mês escolhido, mostra a normal da estação convencional mais próxima (Pelotas, Rio Grande ou Santa Vitória do Palmar) até `INMET_NORMALS_MAX_DISTANCE_KM` (padrão 60 km): chuva, dias com chuva ≥ 1 mm, temperatura média e médias das máximas e mínimas. Jaguarão fica a mais de 100 km de todas e não recebe. A estação de Rio Grande tem falhas no período (sem máximas, sem dias de chuva, sem a média de agosto), que aparecem como "sem dado". As anomalias continuam calculadas sobre a normal ERA5.

### Eventos já registrados
* Registro georreferenciado de eventos adversos (alagamentos, destelhamentos, quedas de árvores, ressacas).
* Cada ocorrência traz a fonte citada no cadastro (ex.: Defesa Civil RS, S2iD, ANA, Praticagem da Barra, SANEP, PRF/Ecosul). Não há integração automática com esses órgãos.
* Também entram eventos de reanálise: chuva ou vento extremos achados na série histórica por `scripts/find_historical_extremes.py`, sem impacto confirmado no local.
* Filtros dinâmicos por município, bairro, nível de severidade e período.

---

## 2. Municípios e Bairros Monitorados (56 Regiões)

O sistema cobre 8 municípios do extremo sul gaúcho (lista mantida em `app/regions_catalog.py`):
1. **Rio Grande:** Centro, Cidade Nova, Vila Junção, Parque Marinha, Parque São Pedro, Cassino, Ilha dos Marinheiros.
2. **Pelotas:** Centro, Laranjal, Areal, Três Vendas, Fragata, São Gonçalo, Colônia / Cascata.
3. **São José do Norte:** Centro, Quinta Secção / Barra, Guarida / Tamandaré, São Caetano, Mar Grosso, Estreito, Bojuru.
4. **São Lourenço do Sul:** Centro, Praia / Barrinha, Lomba / BR-116, Navegantes, Boa Vista, Boqueirão, Harmonia.
5. **Canguçu:** Centro, Vila Nova / ERS-265, Canguçu Velho, Iguatemi, Herval - 3º Dist., Armada, Coxilha dos Campos.
6. **Jaguarão:** Centro, Cerro da Pólvora, Carvalho / BR-116, Vila Kennedy, Ponta Alegre / Mirim, Cerrito / BR-116, Passo do Centurião.
7. **Santa Vitória do Palmar:** Centro, Porto / Lagoa Mirim, Coxilha / BR-471, Praia do Hermenegildo, Barra do Chuí, Curral Alto, Taim / Capilha.
8. **Chuí:** Centro, Acesso Norte / BR-471, Vila América, Bairro Juventude, Várzea do Arroio Chuí, Estrada da Barra, Colônia São João.

---

## 3. Como Executar o Projeto Localmente

### Pré-requisitos
* Python 3.13 (versão do CI e do `.python-version`)
* Gerenciador de pacotes `pip` e ambiente virtual `venv`

### Passo a Passo

```bash
# 1. Clonar o repositório
git clone https://github.com/gabrieltxr/climae-monitoramento-climatico.git
cd climae-monitoramento-climatico

# 2. Criar e ativar o ambiente virtual
python -m venv venv
venv\Scripts\activate      # Windows (PowerShell / CMD)
# source venv/bin/activate # Linux / macOS

# 3. Instalar as dependências
pip install -r requirements.txt

# 4. Criar o banco (aplica as migrations) e popular as 56 regiões
python scripts/seed_regions.py
python scripts/seed_occurrences.py

# 5. Coletar os dados meteorológicos e de tráfego iniciais
python scripts/collect_weather.py

# 6. Sincronizar o histórico climático mensal (ERA5 2000-2026)
python scripts/sync_climate_history.py

# 7. Executar a suíte de testes unitários automatizados
pytest -v

# 8. Iniciar o servidor de desenvolvimento
python run.py
```

Acesse a aplicação no navegador em: **`http://127.0.0.1:5000`**

> **Servindo via WSGI (gunicorn, waitress etc.):** o agendador de coleta só sobe junto
> com a web em `python run.py`. Ao servir `wsgi:app` (ou `run:app`) por um servidor WSGI, rode o
> agendador em **um único** processo separado com `python scripts/run_scheduler.py`
> (e não rode `run.py` ao mesmo tempo, para não duplicar as coletas).

> **SECRET_KEY:** é o sal do hash anônimo dos relatos de energia. Defina uma chave
> própria no `.env` (`python -c "import secrets; print(secrets.token_hex(32))"`).
> Com `CLIMAE_HOST` fora de 127.0.0.1, o `run.py` recusa subir com chave vazia ou
> pública, e o `wsgi.py` (entrada do Vercel e de servidores WSGI) recusa sempre.

> **Atrás de proxy reverso:** defina `TRUSTED_PROXY_COUNT` (ex.: Nginx = 1) para o IP real
> do visitante valer nos limites de relatos de energia. Com 0 (padrão) o `X-Forwarded-For` é
> ignorado, porque o cliente pode forjá-lo. No Vercel já vale 1 sem configurar.

> **Mapa de fundo (CARTO):** os tiles exigem uma chave da CARTO Basemaps em
> `CARTO_BASEMAPS_KEY` no `.env`; sem ela o mapa aparece com o aviso "API KEY REQUIRED".
> A chave é enviada ao navegador de todo visitante, então restrinja-a aos domínios do
> CLIMAE no painel da CARTO.

> **Estações do INMET (opcional):** peça um token por e-mail a `cadastro.act@inmet.gov.br`
> e coloque-o em `INMET_TOKEN` no `.env`. A cada ciclo o agendador lê ontem e hoje das 10
> estações automáticas da região (Rio Grande, Capão do Leão/Pelotas, Jaguarão, Canguçu,
> São Lourenço do Sul, Barra do Chuí, Santa Vitória do Palmar, Taim, Herval e Pinheiro
> Machado). Cada bairro usa a estação mais próxima que esteja publicando, dentro de
> `INMET_MAX_DISTANCE_KM` (padrão 30 km); fora do raio — hoje, parte de São José do Norte
> e de Santa Vitória do Palmar — segue só com os modelos. São dados brutos (o INMET não os
> valida) e ficam guardados por 7 dias.

> **Avisos oficiais do INMET (automático, sem token):** a cada ciclo o agendador lê os avisos
> ativos do INMET (`apiprevmet3.inmet.gov.br/avisos/ativos`) e guarda os que atingem algum
> dos 8 municípios (pelo código IBGE do município; todos os bairros dele recebem o aviso).
> Eles aparecem no painel da região e em `/api/official-warnings`, à parte dos alertas
> próprios do CLIMAE e sem entrar no índice de risco. Cada aviso novo (ou nova versão)
> gera um único e-mail-resumo, se o SMTP estiver configurado. Ficam guardados até 7 dias
> após o fim.
>
> Para economizar tráfego (a lista nacional tem ~750 KB e o INMET não a comprime), cada
> ciclo faz só um HEAD (~2 KB) e baixa a lista quando o tamanho dela muda, ou a cada
> `INMET_AVISOS_FULL_REFRESH_MINUTES` (padrão 60) para pegar mudanças que não alteram o
> tamanho.
>
> **Previsão oficial do INMET por município (automático, sem token):** o agendador lê a
> previsão de 5 dias de cada um dos 8 municípios (`apiprevmet3.inmet.gov.br/previsao/{código IBGE}`)
> no máximo a cada `INMET_PREVISAO_HOURS` (padrão 3) e guarda só a última (resumo em texto,
> temperatura mínima/máxima, umidade e vento descritivo; dias 1–2 por turno). Aparece no painel
> da região, abaixo dos avisos. Não traz chuva em mm nem probabilidade, por isso fica fora do
> índice de risco e dos alertas. Cada município custa ~250 KB por consulta (quase tudo ícone,
> que o CLIMAE descarta), ~16 MB/dia no padrão.

---

## 4. Scripts e Utilitários de Manutenção

* `scripts/seed_regions.py`: Cria/atualiza o esquema do banco (migrations) e cadastra ou atualiza as 56 regiões.
* `scripts/seed_occurrences.py`: Insere a base histórica de ocorrências documentadas.
* `scripts/collect_weather.py`: Executa um ciclo manual de coleta meteorológica e avaliação de risco.
* `scripts/copy_to_postgres.py`: Copia o banco SQLite local para um Postgres vazio (ex.: Neon).
* `scripts/run_scheduler.py`: Executa só o agendador (coleta, purga e consolidação mensal) em processo próprio, para uso com servidor WSGI.
* `scripts/sync_climate_history.py`: Audita a integridade do banco e sincroniza a climatologia ERA5 das 56 regiões.
* `scripts/seed_monthly_climate.py`: Rotina avançada de carga direta da API ERA5 Open-Meteo.
* `scripts/backfill_daily_temp_means.py`: Preenche a média das máximas e das mínimas diárias nos meses já gravados (migration 0005) e nas normais, sem mexer nas outras colunas. Sem `--apply` só conta o que falta; com `--apply` copia o banco antes. Retomável: se o Open-Meteo recusar por limite diário, para e continua de onde parou na próxima execução (`--limit N` processa no máximo N regiões).
* `scripts/build_inmet_normals.py`: Regera `app/data/inmet_normals_1991_2020.json` a partir das planilhas oficiais do INMET (só é preciso se o INMET corrigir as planilhas).
* `scripts/validate_era5_bdmep.py`: Compara o histórico mensal ERA5 do banco com as estações automáticas do INMET (BDMEP, zips anuais de ~90 MB sem token) e gera um relatório em Markdown; só lê o banco (ex.: `--years 2015-2025 --out relatorio.md`).
* `scripts/cleanup_all_regions.py`: Limpeza e reestruturação atômica das regiões.
* `scripts/find_historical_extremes.py`: Procura chuva ou vento extremos na série ERA5 (padrão: ≥ 85 mm/dia ou rajada ≥ 90 km/h); com `--save` grava como eventos de reanálise.
* `scripts/validate_risk_history.py`: Recalcula o índice de risco nos dias dos eventos documentados, para conferir a fórmula contra o histórico.
* `scripts/preflight_check.py`: Verifica o banco e as APIs externas; o `run.py` o executa ao iniciar.
* `scripts/clear_legacy_wind_direction.py`: Apaga a direção do vento gravada antes da correção da média circular (simula por padrão).

### Esquema do banco (migrations)

O esquema é versionado com Flask-Migrate (Alembic), na pasta `migrations/`.

* `python run.py`, `scripts/run_scheduler.py`, `scripts/seed_regions.py` e
  `scripts/seed_monthly_climate.py` aplicam sozinhos as migrations pendentes ao iniciar.
* Bancos criados antes das migrations (por `db.create_all()`) são reconhecidos e marcados
  na revisão inicial, sem recriar nem apagar dados.
* **Servindo via WSGI:** aplique antes de subir os workers: `flask db upgrade`
  (com `FLASK_APP=run.py`, já definido no `.env.example`).
* **Mudou um modelo?** Gere a migration com `flask db migrate -m "descrição"`, revise o
  arquivo criado em `migrations/versions/` e aplique com `flask db upgrade`. Um teste
  falha se algum modelo ficar diferente das migrations.
* Antes de aplicar no banco de produção, pare o servidor e faça uma cópia do arquivo `.db`.
* **Postgres:** defina `DATABASE_URL=postgresql://...`. Para rodar os testes nele, use `TEST_DATABASE_URL=postgresql+psycopg2://...`
  apontando para um banco **vazio e descartável** (os testes apagam as tabelas). O CI roda nos dois bancos.

### Coleta por HTTP (Vercel)

Sem processo permanente, o `vercel.json` agenda duas chamadas, atendidas pelo `wsgi.py`:

* `POST /api/cron/collect` (a cada 30 min): tempo, rodovias, INMET, risco e alertas.
* `POST /api/cron/daily` (1x por dia): purga e consolidação mensal.

As duas exigem `Authorization: Bearer <CRON_SECRET>` e ignoram chamadas repetidas em menos de
5 minutos. Variáveis obrigatórias: `SECRET_KEY`, `DATABASE_URL` (Postgres) e `CRON_SECRET`. As
migrations não rodam sozinhas ali: aplique com `flask --app wsgi db upgrade` apontando para o
banco. Não use junto com o agendador local no mesmo banco.
Nos endereços de teste (preview) os agendamentos nascem desativados. Mesmo assim, defina o
`CRON_SECRET` só em Production, para um teste nunca gravar no banco.

### Publicar boletins oficiais de energia

A tela fica em `/boletins` e pede um token de administrador a cada envio. O token vai só no
header da requisição: não é guardado no navegador nem aparece na URL.

1. Defina no `.env` um token longo e aleatório e reinicie o servidor
   (vazio = publicação desativada):
   `ADMIN_API_TOKEN=` + o resultado de `python -c "import secrets; print(secrets.token_hex(32))"`
2. Preencha o formulário em `/boletins`, ou envie pela API com o token no header `X-Admin-Token`:

```bash
curl -X POST http://127.0.0.1:5000/api/power/bulletins \
  -H "Content-Type: application/json" \
  -H "X-Admin-Token: SEU_TOKEN" \
  -d '{"municipality": "Pelotas", "source": "CEEE Grupo Equatorial", "headline": "Interrupção no Centro", "body": "Equipes em campo; previsão de retorno às 18h.", "affected_customers": 1200, "severity": "critico"}'
```

| Campo | Obrigatório | Observação |
| --- | --- | --- |
| `municipality` | sim | Município como cadastrado nas regiões; `Zona Sul`, `Geral` ou `Rio Grande do Sul` valem para todas as regiões. |
| `headline`, `body` | sim | Título e texto do comunicado. |
| `source` | sim | Quem emitiu o comunicado (ex.: `CEEE Grupo Equatorial`, `Defesa Civil RS`), até 80 caracteres. Não há padrão: o CLIMAE não atribui comunicado a nenhum órgão por conta própria. |
| `affected_customers` | não | Acima de **500**, o painel da região passa a "Interrupção de Energia Confirmada por {source}". |
| `severity` | não | `informativo`, `alerta` (padrão) ou `critico`. |
| `status` | não | `ativo` (padrão). Só boletins ativos das últimas **48 h** aparecem no painel. |
| `region_id` | não | Região específica (opcional; o painel filtra pelo município). |

A data de publicação é sempre o momento do envio. Resposta `201` = publicado;
`403` = token ausente ou errado; `400` = campo obrigatório faltando (inclusive `source`).

---

## 5. Licença e Aviso Legal

Distribuído sob a licença MIT. Consulte `LICENSE` para mais informações.

> ⚠️ **Aviso:** O CLIMAE é uma ferramenta acadêmica e experimental de apoio e visualização situacional. Seus índices de risco não substituem os alertas e diretrizes oficiais emitidos pela **Defesa Civil**, pelo **INMET** ou pelas autoridades públicas competentes.
