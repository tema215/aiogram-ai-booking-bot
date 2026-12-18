# Telegram AI Admin Bot (aiogram 3 + OpenAI + Google Sheets)

[English](#english) | [Русский](#russian)

---

<a id="english"></a>
## English

A modular Telegram bot built with **Python 3.11+**, **aiogram 3.x**, and an **OpenAI-compatible API**. The bot acts as a polite company administrator: answers questions using a price list (`knowledge.txt`), clarifies the client's issue, and books appointments using OpenAI Function Calling.

### Features

- **AI dialogue** via `AsyncOpenAI` (supports OpenAI, OpenRouter, ProxyAPI, DeepSeek, etc. through custom `OPENAI_BASE_URL`).
- **Conversation memory**: last 10 messages per `user_id` stored in memory (with per-user `asyncio.Lock`).
- **System prompt**: company administrator persona grounded in `knowledge.txt`.
- **Function Calling (`create_booking`)**:
  - `create_booking(name, phone, service, comment)`
  - Saves a new row to Google Sheets (`gspread` in a separate thread, non-blocking).
  - Sends a notification to the admin Telegram chat.
  - Returns a status to the model so it can confirm the booking or apologize on failure.
- **UX & error handling**:
  - Keeps `ChatAction.TYPING` while the AI generates a response.
  - Handles photos, stickers, voice, video, documents, location, contacts, and other non-text messages.
  - Graceful `try/except` around AI API and Google Sheets calls — the bot does not crash and replies with an apology on network/API errors.
- **Commands**: `/start`, `/reset` (clears conversation context).

### Project Structure

```text
.
├── bot.py                     # Entry point
├── config.py                  # pydantic-settings configuration (.env)
├── requirements.txt
├── .env.example
├── .gitignore
├── knowledge.txt              # Price list / knowledge base (not committed by default)
├── credentials.json           # Google Service Account key (not committed)
├── handlers/
│   ├── __init__.py
│   └── user.py                # /start, /reset, text and non-text handlers
└── services/
    ├── __init__.py
    ├── ai_service.py          # OpenAI client, history, tools, system prompt
    └── sheets_service.py      # Google Sheets integration
```

### Requirements

- Python 3.11+ (3.14 is also working in the current environment)
- Telegram bot token from [@BotFather](https://t.me/BotFather)
- OpenAI-compatible API key
- Google Service Account with access to Google Sheets (optional for AI-only mode)

### Setup

1. **Clone the repository and install dependencies**

```bash
git clone https://github.com/<your-username>/<repo-name>.git
cd <repo-name>

python -m venv .venv
# Windows:
.venv\Scripts\activate
# Linux/macOS:
source .venv/bin/activate

pip install -r requirements.txt
```

2. **Create `.env`** from `.env.example`:

```env
BOT_TOKEN=123456789:AA...your_token
ADMIN_CHAT_ID=123456789
OPENAI_API_KEY=sk-...your_key
OPENAI_BASE_URL=https://api.openai.com/v1
OPENAI_MODEL=gpt-4o-mini
GOOGLE_SHEETS_ID=your_spreadsheet_id
GOOGLE_CREDENTIALS_PATH=credentials.json
LOG_LEVEL=INFO
```

> For OpenRouter use `https://openrouter.ai/api/v1`; for ProxyAPI use `https://api.proxyapi.ru/openai/v1`; for DeepSeek use `https://api.deepseek.com/v1` (and a tool-capable model).

3. **Add `knowledge.txt`** in the project root with your company price list / FAQ.

4. **(Optional) Configure Google Sheets**

- Create a Service Account in Google Cloud, enable **Google Sheets API**, download the JSON key and save it as `credentials.json` in the project root.
- Share your Google Spreadsheet with the `client_email` from `credentials.json` (role: **Editor**).
- Put the spreadsheet ID from the URL (`.../spreadsheets/d/<ID>/edit`) into `GOOGLE_SHEETS_ID`.
- The header row is created automatically on the first booking.

5. **Network / proxy note**

If `api.telegram.org` is blocked or times out in your region, use a VPN (TUN mode) or configure a proxy in `bot.py`:

```python
from aiogram.client.session.aiohttp import AiohttpSession

session = AiohttpSession(proxy="http://127.0.0.1:10809")  # your proxy address
bot = Bot(
    token=settings.bot_token,
    session=session,
    default=DefaultBotProperties(parse_mode=ParseMode.HTML),
)
```

### Run

```bash
python bot.py
```

### How the booking flow works

1. User asks about a service → bot answers using `knowledge.txt`.
2. Bot clarifies the issue if needed.
3. User provides name, phone, and service.
4. The model calls `create_booking(name, phone, service, comment)`.
5. The bot saves the row to Google Sheets, notifies `ADMIN_CHAT_ID`, and returns the result to the model.
6. The model confirms the booking to the user (or apologizes if saving failed).

---

<a id="russian"></a>
## Русский

Модульный Telegram-бот на **Python 3.11+**, **aiogram 3.x** и **OpenAI-совместимом API**. Бот выступает в роли вежливого администратора компании: отвечает по прайсу из `knowledge.txt`, уточняет проблему клиента и записывает на услугу через OpenAI Function Calling.

### Возможности

- **Диалог с ИИ** через `AsyncOpenAI` (поддерживает OpenAI, OpenRouter, ProxyAPI, DeepSeek и др. через свой `OPENAI_BASE_URL`).
- **Память диалога**: последние 10 сообщений на каждого `user_id` хранятся в памяти (с `asyncio.Lock` на пользователя).
- **Системный промпт**: роль администратора компании, опирающегося на `knowledge.txt`.
- **Function Calling (`create_booking`)**:
  - `create_booking(name, phone, service, comment)`
  - Записывает новую строку в Google Таблицу (`gspread` в отдельном потоке, не блокируя event loop).
  - Отправляет уведомление в Telegram-чат админа.
  - Возвращает статус модели, чтобы она подтвердила запись или извинилась при сбое.
- **UX и обработка ошибок**:
  - Статус `ChatAction.TYPING` («печатает…»), пока ИИ генерирует ответ.
  - Обработка фото, стикеров, голосовых, видео, документов, геолокации, контактов и других non-text сообщений.
  - `try/except` вокруг запросов к AI API и Google Таблицам — бот не падает и пишет пользователю извинение при сетевых/API-ошибках.
- **Команды**: `/start`, `/reset` (сброс контекста диалога).

### Структура проекта

```text
.
├── bot.py                     # Точка входа
├── config.py                  # Конфигурация pydantic-settings (.env)
├── requirements.txt
├── .env.example
├── .gitignore
├── knowledge.txt              # Прайс / база знаний (по умолчанию не коммитится)
├── credentials.json           # Ключ сервисного аккаунта Google (не коммитить)
├── handlers/
│   ├── __init__.py
│   └── user.py                # /start, /reset, текстовые и non-text хендлеры
└── services/
    ├── __init__.py
    ├── ai_service.py          # Клиент OpenAI, история, инструменты, промпт
    └── sheets_service.py      # Интеграция с Google Sheets
```

### Требования

- Python 3.11+ (в текущем окружении работает и 3.14)
- Токен Telegram-бота от [@BotFather](https://t.me/BotFather)
- API-ключ OpenAI-совместимого провайдера
- Сервисный аккаунт Google с доступом к Google Sheets (опционально, для режима без записи)

### Установка

1. **Клонировать репозиторий и установить зависимости**

```bash
git clone https://github.com/<ваш-логин>/<имя-репозитория>.git
cd <имя-репозитория>

python -m venv .venv
# Windows:
.venv\Scripts\activate
# Linux/macOS:
source .venv/bin/activate

pip install -r requirements.txt
```

2. **Создать `.env`** по образцу `.env.example`:

```env
BOT_TOKEN=123456789:AA...ваш_токен
ADMIN_CHAT_ID=123456789
OPENAI_API_KEY=sk-...ваш_ключ
OPENAI_BASE_URL=https://api.openai.com/v1
OPENAI_MODEL=gpt-4o-mini
GOOGLE_SHEETS_ID=id_вашей_таблицы
GOOGLE_CREDENTIALS_PATH=credentials.json
LOG_LEVEL=INFO
```

> Для OpenRouter укажите `https://openrouter.ai/api/v1`; для ProxyAPI — `https://api.proxyapi.ru/openai/v1`; для DeepSeek — `https://api.deepseek.com/v1` (и модель с поддержкой tools).

3. **Добавить `knowledge.txt`** в корень проекта с прайсом и часто задаваемыми вопросами компании.

4. **(Опционально) Настроить Google Таблицу**

- Создайте Service Account в Google Cloud, включите **Google Sheets API**, скачайте JSON-ключ и сохраните как `credentials.json` в корне проекта.
- Откройте доступ к таблице для `client_email` из `credentials.json` с правами **Редактор**.
- Вставьте ID таблицы из URL (`.../spreadsheets/d/<ID>/edit`) в `GOOGLE_SHEETS_ID`.
- Строка заголовков создаётся автоматически при первой записи.

5. **Сеть / прокси**

Если `api.telegram.org` недоступен или даёт таймаут у вашего провайдера, включите VPN (режим TUN) или настройте прокси в `bot.py`:

```python
from aiogram.client.session.aiohttp import AiohttpSession

session = AiohttpSession(proxy="http://127.0.0.1:10809")  # адрес вашего прокси
bot = Bot(
    token=settings.bot_token,
    session=session,
    default=DefaultBotProperties(parse_mode=ParseMode.HTML),
)
```

### Запуск

```bash
python bot.py
```

### Как работает запись

1. Пользователь спрашивает об услуге → бот отвечает по `knowledge.txt`.
2. Бот уточняет проблему, если нужно.
3. Пользователь сообщает имя, телефон и услугу.
4. Модель вызывает `create_booking(name, phone, service, comment)`.
5. Бот пишет строку в Google Таблицу, уведомляет `ADMIN_CHAT_ID` и возвращает результат модели.
6. Модель подтверждает запись клиенту (или извиняется, если сохранить не удалось).