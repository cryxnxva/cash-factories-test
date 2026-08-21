# Future Oracle — план разработки

> Этот файл — единственный источник правды для агента-кодера. Читай его целиком перед началом работы.
> Выполняй шаги по порядку. Не пропускай блоки "Definition of Done" — шаг считается завершённым только когда весь чек-лист пройден.
> Кода приложения в этом файле нет — только архитектура, формулы, сигнатуры и структура.

## 1. Концепция и стек

**Future Oracle** — сервис прогнозирования цен криптовалют (BTC, ETH, SOL) на 7 дней вперёд.

Принцип: прогноз считается из сохранённых в БД данных, каждая цифра трассируется до источника. Никакого рандома.

Два источника данных (без API-ключей, чтобы проверяющий запустил проект без регистрации):
1. **CoinGecko API** (free, без ключа) — дневные цены, объёмы, капитализация
2. **RSS-ленты** (CoinDesk, Cointelegraph) — новости + детерминированный сентимент-скоринг по лексикону

### Стек

| Компонент | Выбор | Обоснование |
|---|---|---|
| Язык | Python 3.12 | — |
| Web | FastAPI | OpenAPI бесплатно, async-совместимость |
| ORM | SQLAlchemy 2.0 **sync** (не async) | Sync-эндпоинты FastAPI уходят в threadpool автоматически; при 3 монетах нагрузка нулевая, а sync-код вдвое проще и надёжнее в написании |
| Миграции | Alembic | Никаких `create_all()` в проде |
| Шедулер | APScheduler | Фоновые джобы внутри процесса FastAPI (lifespan) |
| Конфиг | pydantic-settings + `.env` | 12-factor app |
| Логи | loguru + request_id middleware | Структурированный лог, не print |
| HTTP | httpx + tenacity | Ретраи с экспоненциальной задержкой |
| UI | Jinja2 + Bootstrap 5 + Chart.js | Без Node.js, скриншоты из коробки |
| Тесты | pytest | Моки внешних API через respx |
| Линтер | ruff | Быстрый, замена flake8+isort |
| Инфра | Docker + docker-compose (app + Postgres 16) | `docker-compose up` поднимает всё |
| БД | PostgreSQL 16 (JSONB для factors) | — |

### Структура проекта

```
future-oracle/
├── app/
│   ├── __init__.py
│   ├── main.py                 # FastAPI app, lifespan, запуск шедулера
│   ├── config.py               # pydantic-settings, читает .env
│   ├── database.py             # engine, SessionLocal, Base
│   ├── logging_config.py       # loguru, request_id
│   ├── models/                 # SQLAlchemy-модели (по файлу на таблицу)
│   │   ├── source.py, coin.py, price_history.py,
│   │   ├── news_item.py, prediction.py, accuracy_metric.py
│   ├── schemas/                # Pydantic-схемы API (не отдавать модели БД напрямую!)
│   │   ├── price.py, prediction.py, news.py, accuracy.py
│   ├── repositories/           # слой доступа к данным
│   │   ├── price_repo.py, news_repo.py, prediction_repo.py, accuracy_repo.py
│   ├── services/               # бизнес-логика
│   │   ├── coingecko.py        # клиент цен
│   │   ├── rss_reader.py       # парсер RSS
│   │   ├── sentiment.py        # лексиконный скоринг новостей
│   │   ├── predictor.py        # 3 модели + ансамбль
│   │   ├── summarizer.py       # LLM-суммаризация (GLM) или шаблон
│   │   ├── evaluator.py        # бэктест, метрики, сверка прогноз/факт
│   │   └── backfill.py         # загрузка истории при первом запуске
│   ├── jobs/
│   │   └── scheduler.py        # APScheduler: 4 джобы
│   ├── api/
│   │   ├── deps.py             # get_db, get_coin
│   │   └── routes/
│   │       ├── health.py, coins.py, predictions.py, accuracy.py, news.py
│   └── web/
│       ├── templates/          # base.html, index.html, coin.html
│       └── static/             # bootstrap, chart.js
├── alembic/                    # миграции
├── alembic.ini
├── tests/
│   ├── conftest.py             # фикстуры: тестовая БД (sqlite в памяти или testcontainers), моки API
│   ├── test_predictor.py, test_sentiment.py, test_evaluator.py, test_api.py
├── Dockerfile
├── docker-compose.yml
├── Makefile
├── requirements.txt
├── requirements-dev.txt
├── .env.example
├── .gitignore
├── README.md
└── PLAN.md
```

Слои строго: **API (routes) → Service → Repository**. Роутеры тонкие: валидация входа, вызов сервиса, возврат Pydantic-схемы. SQLAlchemy-модель никогда не покидает репозиторий как ответ API.

---

## 2. Схема БД (6 таблиц)

### 2.1 `sources` — реестр источников
| Поле | Тип | Примечание |
|---|---|---|
| id | PK | — |
| name | VARCHAR(100) | 'coingecko', 'coindesk-rss' |
| type | VARCHAR(20) | 'price' \| 'news' |
| url | VARCHAR(500) | базовый URL источника |
| is_active | BOOLEAN | — |
| created_at | TIMESTAMPTZ | — |

Сидируется при первом запуске (2 записи: coingecko, rss).

### 2.2 `coins` — отслеживаемые монеты
| Поле | Тип | Примечание |
|---|---|---|
| id | PK | — |
| symbol | VARCHAR(10) UNIQUE | 'BTC' |
| name | VARCHAR(100) | 'Bitcoin' |
| coingecko_id | VARCHAR(100) | 'bitcoin' |
| created_at | TIMESTAMPTZ | — |

Сидится из env `COINS` (формат `BTC:bitcoin,ETH:ethereum,SOL:solana`).

### 2.3 `price_history` — история цен
| Поле | Тип | Примечание |
|---|---|---|
| id | PK | — |
| coin_id | FK → coins.id | — |
| source_id | FK → sources.id | — |
| captured_at | DATE | дата закрытия дневной свечи, БЕЗ времени (время загрузки — в fetched_at; сюда не писать timestamp) |
| price | NUMERIC(20,8) | цена закрытия дня, USD |
| volume_24h | NUMERIC(30,8) | — |
| market_cap | NUMERIC(30,8) NULL | nullable: CoinGecko market_caps бывают неполными по дням/монетам |
| fetched_at | TIMESTAMPTZ | когда реально загрузили |

**UNIQUE(coin_id, source_id, captured_at)** — идемпотентность джоб. Вставка только через `INSERT ... ON CONFLICT DO NOTHING`.

### 2.4 `news_items` — сырые новости + сентимент
| Поле | Тип | Примечание |
|---|---|---|
| id | PK | — |
| source_id | FK → sources.id | — |
| title | TEXT | — |
| url | VARCHAR(500) UNIQUE | дедупликация новостей |
| published_at | TIMESTAMPTZ | из RSS |
| sentiment_score | FLOAT | [-1, 1], считается лексиконом при вставке |
| fetched_at | TIMESTAMPTZ | — |

Закрывает требование задания "сырые записи" для второго источника.

### 2.5 `predictions` — прогнозы
| Поле | Тип | Примечание |
|---|---|---|
| id | PK | — |
| coin_id | FK → coins.id | — |
| created_at | TIMESTAMPTZ | момент расчёта |
| target_date | DATE | на какую дату прогноз |
| horizon_days | INT | 7 |
| model_name | VARCHAR(50) | 'ensemble' |
| predicted_price | NUMERIC(20,8) | итог (сентимент-коррекция учтена) |
| interval_low | NUMERIC(20,8) | 80% интервал, низ |
| interval_high | NUMERIC(20,8) | 80% интервал, верх |
| confidence | FLOAT | [0, 1] |
| direction | VARCHAR(10) | 'up' \| 'down' \| 'flat' (порог ±0.5%) |
| sentiment_adjustment | FLOAT | доля коррекции (напр. 0.003) |
| risk_level | VARCHAR(10) | 'LOW' \| 'MEDIUM' \| 'HIGH' |
| risk_reason | TEXT | почему может не сработать |
| factors | JSONB | трассировка: вклад каждой модели + сентимент (см. ниже) |
| summary | TEXT | текст для карточки: LLM или шаблон |
| summary_cached | TEXT | кэш LLM-ответа (см. шаг 7, summarizer) |
| status | VARCHAR(20) | 'pending' \| 'hit' \| 'miss' |
| actual_price | NUMERIC(20,8) NULL | заполняет evaluator |
| evaluated_at | TIMESTAMPTZ NULL | — |

Структура `factors` (JSONB):
```json
{
  "models": [
    {"name": "sma", "forecast": 61000.0, "weight": 0.31, "sigma": 1800.0},
    {"name": "linreg", "forecast": 63500.0, "weight": 0.42, "sigma": 1200.0},
    {"name": "ema", "forecast": 60500.0, "weight": 0.27, "sigma": 2100.0}
  ],
  "ensemble_price": 61900.0,
  "current_price": 61500.0,
  "news": {
    "avg_sentiment_7d": 0.15,
    "news_count_7d": 23,
    "adjustment": 0.00075
  },
  "window_days": 60
}
```

### 2.6 `accuracy_metrics` — метрики точности
| Поле | Тип | Примечание |
|---|---|---|
| id | PK | — |
| model_name | VARCHAR(50) | 'sma' \| 'linreg' \| 'ema' \| 'ensemble' |
| coin_id | FK → coins.id NULL | NULL = по всем монетам |
| mae | FLOAT | mean abs error, USD |
| rmse | FLOAT | root mean squared error, USD |
| mape | FLOAT | mean abs pct error, % |
| interval_hit_rate | FLOAT | доля прогнозов, где факт попал в интервал |
| sample_size | INT | число наблюдений |
| calculated_at | TIMESTAMPTZ | — |

**UNIQUE(model_name, coin_id)** — upsert при пересчёте. Веса ансамбля читаются отсюда (σ = RMSE соответствующей модели).

Связь данных: `news_items.url` → скорится при вставке → `avg_sentiment_7d` попадает в `predictions.factors.news` → влияние видно в карточке прогноза. Цикл замкнут.

---

## 3. Алгоритм

### 3.1 Три модели (окно обучения 60 дней, вход — список дневных цен)

Все функции — чистые (pure), без побочных эффектов, в `app/services/predictor.py`:

```python
def calculate_sma(prices: list[float], window: int = 14) -> float:
    """Простое скользящее среднее последних `window` цен.
    SMA = (1/N) * sum(prices[-N:])
    Возвращает SMA последнего дня (плоская экстраполяция)."""

def calculate_linear_regression(prices: list[float]) -> tuple[float, float]:
    """МНК по (x = индекс дня 0..n-1, y = price).
    b = (n*Σxy − Σx*Σy) / (n*Σx² − (Σx)²)
    a = (Σy − b*Σx) / n
    Возвращает (slope=b, intercept=a). Прогноз на t+h: a + b*(n-1+h)."""

def calculate_ema(prices: list[float], window: int = 14) -> float:
    """Экспоненциальное среднее, α = 2/(window+1).
    EMA_t = α*P_t + (1−α)*EMA_{t−1}, EMA_0 = P_0.
    Возвращает EMA последнего дня (плоская экстраполяция)."""

def predict(
    prices: list[PricePoint],          # 60+ дневных цен, отсортированы по дате
    news_sentiment: float | None,      # avg_sentiment_7d из news_items (None = новостей нет)
    horizont_days: int = 7,
) -> PredictionResult:
    """Главный вход. Читает σ моделей из accuracy_metrics — НЕТ, чистая функция:
    сигмы передаются отдельно (см. ансамбль). Возвращает PredictionResult."""
```

Для тестируемости: `predict` принимает на вход `model_sigmas: dict[str, float]` (из репозитория их достаёт вызывающий сервис). Чистая функция = простые юнит-тесты.

### 3.2 Ансамбль (веса — обратная дисперсия)

1. Каждая модель i даёт прогноз `f_i` на target_date и имеет σ_i (RMSE на бэктесте, ошибка 7-дневного горизонта).
2. Вес: `w_i = (1/σ_i²) / Σ_j (1/σ_j²)`. Если метрик ещё нет (первый запуск до бэктеста) — равные веса 1/3.
3. `ensemble_price = Σ w_i * f_i`
4. `σ_ens = sqrt(Σ w_i² * σ_i²)` (дисперсия взвешенной суммы)
5. 80% интервал: `ensemble_price ± 1.2816 * σ_ens` (1.2816 = квантиль 90% нормального)

### 3.3 Сентимент-коррекция

- `avg_sentiment_7d` = средний `sentiment_score` новостей монеты за 7 дней (новость привязывается к монете по ключевым словам в заголовке: BTC/Bitcoin, ETH/Ethereum, SOL/Solana).
- `adjustment = avg_sentiment_7d * 0.005` → максимум ±0.5% цены. Мягкая поправка, не замена моделям.
- `predicted_price = ensemble_price * (1 + adjustment)` (adjustment = 0, если новостей < 3 — шум отсекаем).

### 3.4 Уверенность

- Стартовое значение: 0.80 (номинальный уровень 80% интервала).
- Пересчитывается evaluator'ом: как только по монете есть ≥10 оценённых прогнозов, `confidence = interval_hit_rate` ансамбля. Числа сходятся: интервал → факт → hit rate → confidence.

### 3.5 Риск

Счёт рисков, каждый триггер — +1:
1. Волатильность: σ дневных доходностей за 30 дней > 4% → +1
2. Расхождение моделей: `(max(f_i) − min(f_i)) / mean(f_i)` > 3% → +1
3. Свежесть данных: последняя цена старше 48 часов → +1
4. Новостной фон: avg_sentiment_7d < −0.3 → +1

Итог: 0 = LOW, 1 = MEDIUM, ≥2 = HIGH. `risk_reason` — текст с перечислением сработавших триггеров (проверяющий должен видеть, ПОЧЕМУ риск такой).

### 3.6 Как система понимает, что ошиблась (evaluator)

Джоба раз в сутки:
1. Берёт прогнозы со `status='pending'` и `target_date < сегодня` (строго меньше: текущий день ещё не закрыт, в БД для него лежит только частичная свеча — оценивать по ней нельзя).
2. Сопоставляет с фактической ценой (`price_history` за target_date).
3. `hit`, если `interval_low <= actual <= interval_high`, иначе `miss`.
4. Пересчитывает MAE/RMSE/MAPE/hit_rate по каждой модели и ансамблю → upsert в `accuracy_metrics` → веса ансамбля обновляются на следующем прогнозе. Цикл самообучения замкнут.

### 3.7 Бэктест при первом запуске (backfill)

- Загружаем 120 дней истории (env `BACKFILL_DAYS=120`; запас нужен, чтобы 30 тестовых точек с горизонтом +7 имели фактическую цену; в README формулировка "backfill 90 дней истории" — train 60 / predict 30).
- Для каждой монеты, для каждой точки t = 67..96 (30 точек): train на ценах [t−60, t), прогноз на t+7, факт = цена t+7.
- Так получаются: 30 прогнозов × 4 модели (3 + ensemble) → начальные `accuracy_metrics` → веса ансамбля → ревьюер сразу видит реальные цифры в `/api/accuracy`, а не пустоту.
- Ретроспективные прогнозы пишутся в `predictions` с `created_at = дата точки бэктеста` (честная история, метрики не врут).

### 3.8 Сентимент-лексикон (`app/services/sentiment.py`)

```python
def score_title(title: str) -> float:
    """Возвращает [-1, 1]. Сумма весов найденных слов / sqrt(кол-во слов),
    клампится в [-1, 1]."""

def average_sentiment(items: list[NewsItem], days: int = 7) -> float | None:
    """Средний скор за последние N дней. None, если < 3 новостей."""

def match_coin(title: str) -> str | None:
    """'BTC' | 'ETH' | 'SOL' | None — по ключевым словам в заголовке."""
```

Лексикон: ~30–40 слов, словарь в коде (bullish: surge, rally, adoption, approval, etf, gain, record, bullish, upgrade...; bearish: crash, hack, ban, lawsuit, dump, loss, exploit, bearish, sell-off, liquidation...). Детерминированно и объяснимо в README.

---

## 4. Пошаговый план разработки

> Порядок шагов не менять. Каждый шаг заканчивается DoD — не прошёл DoD, не идёшь дальше.

### Шаг 0.5 — .env.example

Файл в корне:

```
DATABASE_URL=postgresql+psycopg2://postgres:postgres@db:5432/future_oracle
COINS=BTC:bitcoin,ETH:ethereum,SOL:solana
GLM_API_KEY=
RSS_FEEDS=https://www.coindesk.com/arc/outboundfeeds/rss/,https://cointelegraph.com/rss
COINGECKO_BASE_URL=https://api.coingecko.com/api/v3
BACKFILL_DAYS=120
PREDICTION_HORIZON_DAYS=7
LOG_LEVEL=INFO
```

**DoD:**
- [ ] `.env.example` создан со всеми переменными из списка выше
- [ ] `.gitignore` содержит `.env` (и не содержит `.env.example`)
- [ ] `GLM_API_KEY` пустой по умолчанию (ключ опционален)

### Шаг 1 — скелет проекта

- `git init`, ветка `main`, `.gitignore` (venv, __pycache__, .env, *.pyc, .pytest_cache, graphify-out/)
- `requirements.txt`: fastapi, uvicorn[standard], sqlalchemy, psycopg2-binary, alembic, apscheduler, pydantic-settings, httpx, tenacity, feedparser, jinja2, loguru
- `requirements-dev.txt`: pytest, respx, ruff
- `app/config.py`: pydantic-settings `Settings`, singleton через `get_settings()` с `lru_cache`
- `app/main.py`: пустое FastAPI-приложение + lifespan-заглушка
- `Makefile`: `setup`, `run`, `lint`, `test`

**DoD:**
- [ ] Файлы созданы, `pip install -r requirements.txt -r requirements-dev.txt` проходит без ошибок
- [ ] `uvicorn app.main:app --reload` стартует, `GET /` не падает
- [ ] `ruff check app/` чистый
- [ ] `make setup && make lint` работают

### Шаг 2 — Docker

- `Dockerfile`: python:3.12-slim, копирование requirements, установка, копирование app, CMD uvicorn
- `docker-compose.yml`: сервисы `app` (build .) и `db` (postgres:16, volume, healthcheck pg_isready), app зависит от db с condition: service_healthy
- env-переменные прокинуты, `DATABASE_URL` указывает на хост `db`
- `Makefile`: цели `up` (docker-compose up -d --build), `down`, `migrate` (docker-compose exec app alembic upgrade head), `seed` (docker-compose exec app python -m app.services.backfill)

**DoD:**
- [ ] `make up` поднимает app + db без ошибок
- [ ] Контейнер db проходит healthcheck, app ждёт его (не падает на старте с connection refused)
- [ ] `make down && make up` идемпотентны
- [ ] `docker-compose logs app` показывает старт uvicorn

### Шаг 3 — модели + Alembic

- `app/database.py`: engine из `DATABASE_URL`, `SessionLocal` (sessionmaker), `Base` (DeclarativeBase)
- 6 моделей из раздела 2, по файлу на таблицу, все UNIQUE-констрейнты из схемы (особенно `price_history(coin_id, source_id, captured_at)` и `accuracy_metrics(model_name, coin_id)`)
- `alembic init alembic`, настройка `env.py` на `DATABASE_URL` и метаданные, initial migration автогеном
- Метод `seed_static_data()` (сиды sources + coins из env) — вызывается из backfill

**DoD:**
- [ ] `alembic upgrade head` накатывает все 6 таблиц (проверить `\dt` в psql или через Makefile)
- [ ] `alembic downgrade base && alembic upgrade head` откатывается и накатывается без ошибок
- [ ] Все UNIQUE-констрейнты реально есть в миграции (проверить код миграции глазами)
- [ ] `ruff check app/` чистый

### Шаг 4 — логирование

- `app/logging_config.py`: loguru, формат с request_id, уровень из env, вывод в stdout
- Middleware: генерирует `X-Request-ID` (uuid4[:8]), кладёт в contextvars, пишет в заголовок ответа
- Каждый роут и джоба логируют вход/выход/ошибки

**DoD:**
- [ ] Логи содержат request_id, два разных запроса — разные id
- [ ] Ответ API содержит заголовок `X-Request-ID`
- [ ] Ошибка в ручке логируется с трейсбеком, не падает приложение
- [ ] `ruff check app/` чистый

### Шаг 5 — интеграции (CoinGecko, RSS)

- `app/services/coingecko.py`: httpx-клиент, `fetch_daily_prices(coin_id, days) -> list[PricePoint]`, декоратор tenacity: 3 ретрая, экспоненциальная задержка, retry только на 5xx/таймаут
- `app/services/rss_reader.py`: feedparser, `fetch_news(feeds) -> list[RawNewsItem]`
- Внешние вызовы только здесь. Никаких httpx вне services/интеграций
- Джоба тестового запуска в main (временно) — убедиться, что данные реально приходят

**DoD:**
- [ ] `fetch_daily_prices('bitcoin', 120)` возвращает 120 записей с ценами
- [ ] `fetch_news` возвращает заголовки и даты из обеих лент
- [ ] При выключенном интернете/недоступном API: 3 ретрая с задержкой, потом понятная ошибка в лог, приложение живо
- [ ] `ruff check app/` чистый

### Шаг 6 — repositories

- `price_repo`: `upsert_prices(session, rows)` через `ON CONFLICT DO NOTHING`, `get_last_n(session, coin_id, n)`, `get_price_for_date`
- `news_repo`: `insert_news_if_new(session, items)` (дедуп по url), `recent_for_coin(session, coin_id, days)` (фльтр по match_coin при вставке — сохраняем связку в поле или фильтруем в sentiment-сервисе)
- `prediction_repo`: `create`, `get_pending_matured`, `list_for_coin`
- `accuracy_repo`: `upsert_metrics`, `get_sigmas(session, coin_id) -> dict[str, float]`
- Все функции принимают `session` — транзакциями управляет вызывающий сервис/роут

**DoD:**
- [ ] Повторный вызов `upsert_prices` с теми же данными не создаёт дубликаты (юнит-тест)
- [ ] Повторная вставка новости с тем же url игнорируется
- [ ] `ruff check app/` чистый

### Шаг 7 — services: ядро

- `sentiment.py` — по разделу 3.8
- `predictor.py` — по разделу 3.1–3.5: три модели, ансамбль, интервал, risk scoring. `PredictionResult` — dataclass: predicted_price, interval_low, interval_high, confidence, direction, sentiment_adjustment, risk_level, risk_reason, factors(dict)
- `evaluator.py` — по разделу 3.6: `evaluate_matured(session)`, `recompute_metrics(session)`
- `backfill.py` — по разделу 3.7: `run_backfill()` — грузит историю, делает бэктест, пишет прогнозы и метрики. Точка входа `python -m app.services.backfill`
- `summarizer.py`: `build_summary(prediction, coin) -> str`. Если `GLM_API_KEY` задан — вызов GLM API (httpx, модель glm-4.7-flash, конецпойнт Z.ai), ответ пишется в `summary_cached`; идентичный числовой прогноз + дата → берём из `summary_cached`, API не дёргаем. Ключа нет → f-строка-шаблон: "Ансамбль из 3 моделей предсказывает {price} к {date} ({direction}, уверенность {confidence}%). Главный вклад: {top_model}. Риск: {risk_level} — {risk_reason}". Ошибка LLM → fallback на шаблон, приложение не падает

**DoD:**
- [ ] Юнит-тесты: `calculate_sma` на известном ряде сходится в ручную посчитанное значение; linreg на линейных данных восстанавливает slope/intercept точно; EMA сходится с ручным расчётом
- [ ] Тест: ансамбль с равными сигмами = среднее трёх прогнозов; вес растёт при уменьшении σ
- [ ] Тест: интервал 80% симметричен, confidence в [0,1]
- [ ] Тест: risk scoring — каждый из 4 триггеров меняет level
- [ ] Тест: sentiment — известные bullish/bearish заголовки дают скор правильного знака; <3 новостей → None
- [ ] Тест: summarizer без ключа возвращает шаблон, с моком API — LLM-текст, при ошибке API — шаблон
- [ ] `pytest tests/` зелёный, `ruff check app/` чистый

### Шаг 8 — APScheduler

- `app/jobs/scheduler.py`: AsyncIOScheduler (или BackgroundScheduler — единый выбор с sync SQLAlchemy: BackgroundScheduler + своя сессия на джобу), стартует в lifespan, shutdown на выходе
- 4 джобы, каждая создаёт свою сессию через контекст-менеджер и ловит свои исключения (падение джобы не роняет приложение):
  1. `fetch_prices` — раз в день в 00:05 UTC: работаем с дневными свечами (`interval=daily`), чаще бессмысленно — CoinGecko вернёт тот же результат и только съест лимиты. Должна отработать ДО `make_predictions`
  2. `fetch_news` — каждые 30 минут
  3. `make_predictions` — раз в сутки в 00:10 UTC (после `fetch_prices` — свежая закрытая свеча уже в БД), для каждой монеты
  4. `evaluate_predictions` — раз в сутки в 01:10 UTC (после `make_predictions`; свеча за закрывшийся день загружена джобой 00:05)
- Все джобы идемпотентны за счёт UNIQUE-констрейнтов (повторный запуск не дублирует данные)

**DoD:**
- [ ] Джобы видны в логах при старте, выполняются по расписанию (для проверки можно временно ставить интервал 30 сек)
- [ ] Ручной двойной запуск fetch_prices подряд не создаёт дублей в price_history
- [ ] Джоба с принудительной ошибкой логирует её, приложение и остальные джобы живы
- [ ] Корректный shutdown при остановке приложения (нет утечек сессий)

### Шаг 9 — API

Тонкие роутеры: валидация → сервис → Pydantic-схема. Для каждого эндпоинта заполнить `summary`, `description`, `response_model` (OpenAPI из раздела 6). Ошибки: 404 с телом `{"detail": "..."}` для неизвестной монеты.

**DoD:**
- [ ] Все эндпоинты из раздела 6 работают через curl
- [ ] `/docs` открывается, все ручки описаны, у схем заполнены примеры (`model_config = ConfigDict(json_schema_extra={"example": ...})`)
- [ ] Ответы API не содержат SQLAlchemy-моделей напрямую (только Pydantic-схемы)
- [ ] `/health` возвращает 200 при живой БД и 503 при мёртвой
- [ ] Тест API (test_api.py): main-флоу с моками сервисов — зелёный

### Шаг 10 — UI

- `templates/base.html`: Bootstrap 5 (CDN), навбар, базовый шаблон
- `templates/index.html`: список монет — карточки: текущая цена, последний прогноз, direction-бейдж (зелёный/красный/серый), confidence
- `templates/coin.html`: карточка прогноза — цифры (predicted, интервал, confidence, риск+причина), график Chart.js (120 дней истории + точка прогноза с интервалом error-bar), таблица факторов из JSONB (модель/вес/прогноз/σ), список новостей с сентимент-бейджами, summary-текст
- Данные для графиков — inline JSON в data-атрибутах или `/api/...` эндпоинты

**DoD:**
- [ ] `GET /` рендерит список монет с реальными данными из БД
- [ ] Карточка монеты показывает все элементы: прогноз, интервал, уверенность, риск, факторы, новости, summary
- [ ] График рисуется, точка прогноза визуально отделена от истории
- [ ] Сделаны скриншоты обеих страниц (складываются потом в README или `screenshots/`)
- [ ] Без JS-ошибок в консоли браузера

### Шаг 11 — тесты (полный прогон)

- `conftest.py`: фикстура БД (sqlite в памяти или postgres в testcontainers — выбрать простое), моки CoinGecko/RSS через respx, фабрики данных
- Минимум покрытий: predictor (модели+ансамбль+риск), sentiment, evaluator (hit/miss логика, пересчёт метрик), summarizer, API smoke, идемпотентность upsert'ов
- Названия тестов описывают поведение: `test_ensemble_weights_shift_to_accurate_model`, `test_upsert_prices_is_idempotent`

**DoD:**
- [ ] `pytest tests/ -v` — все зелёные, ≥ 25 тестов
- [ ] Внешние API в тестах замоканы (сетевых вызовов в CI нет)
- [ ] `ruff check app/ tests/` чистый
- [ ] `make test` работает

### Шаг 12 — README, Graphify, финализация

- `README.md` (см. структуру ниже)
- Скриншоты интерфейса в `screenshots/`
- Graphify-граф проекта: `graphify .` в корне → `graphify-out/` (graph.html + GRAPH_REPORT.md), опционально `--obsidian` для vault
- Финальный чек: свежий клон → `docker-compose up` → `make migrate` → `make seed` → работающий сервис с данными

README-структура (обязательные разделы):
1. Что это, тема и подход
2. Как запустить (docker-compose + make, и без Docker для локальной разработки)
3. Источники данных (CoinGecko + RSS, почему без ключей)
4. Схема БД (6 таблиц, зачем каждая)
5. Алгоритм (формулы, веса, сентимент-коррекция, риск)
6. Какие цифры сходятся (пример: прогноз → факторы → метрики → веса; как проверить по `/api/accuracy`)
7. Как система понимает, что ошиблась (evaluator)
8. Что использовано из AI (GLM для summary — опционально; AI для написания кода)
9. Скриншоты

**DoD:**
- [ ] README покрывает все 9 пунктов
- [ ] Скриншоты лежат в репозитории и открываются
- [ ] `graphify-out/graph.html` генерируется без ошибок
- [ ] Fresh-clone тест пройден: незнакомый человек поднимает проект по README за 5 минут
- [ ] `git log` чистый, секретов в репозитории нет (GLM_API_KEY только в .env)

---

## 5. Фичи (4 выбранных + 1 бонус)

Из списка "классных фич" выбраны по соотношению эффект/трудозатраты:

| # | Фича | Где в плане |
|---|---|---|
| 1 | **Backtesting** — ретроспективная проверка, MAE/RMSE/MAPE/hit_rate | Шаг 7 (evaluator, backfill), `/api/accuracy` |
| 2 | **Confidence score** — 80% интервал, confidence из hit_rate | Раздел 3.4 |
| 3 | **Ансамбль 3 моделей** — SMA + linreg + EMA, веса по обратной дисперсии | Раздел 3.2 |
| 4 | **Идемпотентные джобы** — UNIQUE + ON CONFLICT DO NOTHING | Разделы 2.3, 2.4, шаг 8 |
| 5 | Бонус: **tenacity-ретраи** для внешних API | Шаг 5 |

Не делаем (осознанно, чтобы не перегрузить тестовое): rate-limiting, Prometheus-метрики, Redis-кэш (кэш LLM живёт в `summary_cached`).

Выбор и обоснование этих фич — обязательный пункт README.

---

## 6. Endpoints

| Метод | Путь | Назначение |
|---|---|---|
| GET | `/health` | Health-check: ping БД, 200/503 |
| GET | `/` | UI: список монет с последними прогнозами |
| GET | `/coins/{symbol}` | UI: карточка прогноза (график, факторы, новости, summary) |
| GET | `/api/coins` | JSON-список монет с текущими ценами |
| GET | `/api/coins/{symbol}/prices?days=90` | История цен |
| GET | `/api/coins/{symbol}/predictions` | История прогнозов монеты (со статусами hit/miss) |
| POST | `/api/coins/{symbol}/predict` | Сгенерировать свежий прогноз сейчас |
| GET | `/api/coins/{symbol}/latest` | Последний прогноз |
| GET | `/api/accuracy` | Метрики всех моделей (по монетам и общие) |
| GET | `/api/news?limit=50` | Свежие новости с сентиментом |
| GET | `/docs` | OpenAPI-документация |

---

## 7. Команды Makefile

```makefile
setup:     # создать venv, установить requirements + dev
up:        # docker-compose up -d --build (app + postgres)
down:      # docker-compose down
migrate:   # alembic upgrade head (в контейнере)
seed:      # backfill 120 дней + бэктест + сиды sources/coins (python -m app.services.backfill)
run:       # uvicorn app.main:app --reload (локально, без Docker)
test:      # pytest tests/ -v
lint:      # ruff check app/ tests/
fmt:       # ruff format app/ tests/
```

`make seed` обязателен в сценарии первого запуска: без него `/api/accuracy` пуст, а главное "джун+"-впечатление (реальные цифры метрик сразу) теряется.

---

## Правила для агента-кодера (прочитать перед стартом)

1. Никаких TODO, заглушек и "временно". Функция либо работает, либо её нет.
2. Никакого кода вне структуры из раздела 1. Слои API → Service → Repository не смешивать.
3. SQLAlchemy-модели не возвращаются из API — только Pydantic-схемы.
4. Секреты только через env. В коде и README — никаких ключей.
5. Каждый шаг завершай прогоном DoD-чеклиста. Не прошёл — чини, потом дальше.
6. После каждого шага: `ruff check app/ tests/` и `pytest` зелёные.
7. Числа должны сходиться: любой прогноз в БД обязан иметь заполненный `factors` — трассируемость важнее красоты.
8. Формулы из раздела 3 — канонические. Не "улучшай" их без явной просьбы.
