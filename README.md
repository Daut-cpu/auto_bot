# auto_bot — Telegram-агрегатор объявлений Абхазии

Бот собирает объявления с сайтов Абхазии (автомобили, продажа и аренда недвижимости), нормализует их и рассылает пользователям новые объявления по их фильтрам. Реализовано по ТЗ v2.2.

- Язык интерфейса — русский; MVP полностью бесплатный (роли `ADMIN`, `FREE`, архитектура `PREMIUM`).
- Из пользовательских данных хранится только Telegram ID; контакты продавцов не собираются, фото не скачиваются.
- Стек: Python 3.13, aiogram 3, PostgreSQL 16, Redis 7, SQLAlchemy 2 (async), Alembic, httpx + selectolax, Docker Compose.

## Быстрый старт (Docker)

```bash
cp .env.example .env
```

В `.env` обязательно заполните: `BOT_TOKEN`, `ADMIN_TELEGRAM_ID`, `HASH_SALT`, `POSTGRES_PASSWORD`, `REDIS_PASSWORD`, `BACKUP_PASSPHRASE`. Для паролей используйте буквы и цифры. Адреса `DATABASE_URL` и `REDIS_URL` Docker Compose собирает сам.

```bash
docker compose up -d --build
docker compose logs -f bot worker
```

Если PostgreSQL однажды запустился с другим паролем, он хранится в томе `pgdata`, и новый пароль из `.env` не подействует. На новой установке без данных том можно удалить: `docker compose down -v` (удаляет все данные БД).

Сервисы: `postgres` и `redis` (только внутренняя сеть, без публикации портов), `migrate` (применяет миграции и завершается), `bot` (интерфейс + отправка уведомлений), `worker` (парсеры, сопоставление с фильтрами, курсы валют, очистка), `backup` (ежедневная зашифрованная копия). Все сервисы перезапускаются автоматически (`restart: unless-stopped`).

**Режим webhook (необязательно):** задайте `WEBHOOK_BASE_URL` (HTTPS) и `WEBHOOK_SECRET`. Бот слушает порт только на `127.0.0.1`; снаружи нужен обратный прокси с TLS (nginx/caddy). Заголовок `X-Telegram-Bot-Api-Secret-Token` проверяется. Без `WEBHOOK_BASE_URL` используется long polling.

## Локальная разработка и тесты

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
# нужны PostgreSQL (БД bot_test) и Redis на localhost
TEST_DATABASE_URL=postgresql+asyncpg://postgres@localhost:5432/bot_test pytest
```

Тесты (79) покрывают: нормализацию (цены, валюты, периоды, маскирование контактов, локации, ID объявлений), правило отсутствующих полей и все фильтры, экранирование карточек, парсеры (пагинация, 404, блокировка, robots.txt; abkhazrealty.com — на сохранённых реальных страницах), идентификацию/реестр/прогрев/статус «снято», дедупликацию уведомлений, сроки хранения, удаление аккаунта и журнал удалений, независимость парсеров, курсы валют, а также сквозные сценарии бота (регистрация, создание фильтра, первичная выдача и «Показать ещё», защита от подмены `callback_data`, анти-абьюз лимиты, админ-панель с журналом, фото по ссылке с запасным вариантом, статус `bot_blocked_by_user`).

## Структура

```
app/
  bot_main.py          процесс бота (polling/webhook) + очередь уведомлений
  worker_main.py       фоновые задачи: парсеры, сопоставление, курсы, очистка, оповещения админа
  manage.py            служебные команды (seed, apply-deletion-journal, warmup-all, cleanup)
  config.py, privacy.py  настройки из окружения; хэширование ID и маскирование логов
  db/                  модели (схема БД) и сессии
  parsers/             модули источников: base, http (вежливый клиент), configurable, abkhazrealty, abkhaz_auto
  processing/          нормализация: цены/валюты/периоды, контакты, URL, локации, транспорт
  services/            ingest, matching (Filter Engine), dispatch, notifier, cards, currency, cleanup,
                       accounts, audit, settings, stats, seed
  bot/                 handlers (start, filters, profile, admin, fallback), middlewares, клавиатуры, тексты
migrations/            Alembic
scripts/               backup.sh, restore.sh, export-journal.sh
docs/                  архитектура, аудит источников, хранение и резервное копирование, политика конфиденциальности, администрирование
```

## Документация

- [docs/architecture.md](docs/architecture.md) — архитектура, потоки данных, схема БД.
- [docs/sources_audit.md](docs/sources_audit.md) — аудит источников и настройка парсеров.
- [docs/data_retention_and_backup.md](docs/data_retention_and_backup.md) — сроки хранения, очистка, резервное копирование и восстановление.
- [docs/admin_guide.md](docs/admin_guide.md) — администрирование.
- [docs/privacy_policy.md](docs/privacy_policy.md) — проект политики конфиденциальности (для проверки юристом).
- [docs/open_questions.md](docs/open_questions.md) — допущения и вопросы для согласования с заказчиком.
