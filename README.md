# 🎀 Isada Music Bot

Telegram-бот, который скачивает музыку **по названию** или **по ссылке**.
Нежное оформление, обложки, мгновенная отправка. *Специально для Исады* 💗

## ✨ Возможности

- 🔎 **Поиск по названию** — пишешь песню или исполнителя, бот показывает 5 вариантов, выбираешь кнопкой.
- 🔗 **Скачивание по ссылке** — YouTube, YouTube Music, SoundCloud и [всё, что умеет yt-dlp](https://github.com/yt-dlp/yt-dlp/blob/master/supportedsites.md).
- 🖼 Трек приходит с обложкой, названием и исполнителем.
- ⚡ **Быстро:**
  - аудио отправляется как есть (M4A), без перекодирования;
  - пока выбираешь трек из списка, бот уже качает все 5 вариантов;
  - уже отправленные треки запоминаются и приходят мгновенно.
- 🔁 Работа 24/7 на Windows: автозапуск, перезапуск при сбоях, ежедневное обновление yt-dlp.

## 🚀 Установка

Нужны **Python 3.10+**, **ffmpeg** и **Deno** (yt-dlp использует его для YouTube).

```powershell
git clone https://github.com/<твой-ник>/isada-music-bot.git
cd isada-music-bot
pip install -r requirements.txt
winget install Gyan.FFmpeg DenoLand.Deno
```

1. Создай бота у [@BotFather](https://t.me/BotFather) (`/newbot`) и скопируй токен.
2. Скопируй `.env.example` в `.env` и вставь токен в `BOT_TOKEN=`.
3. Запусти:
   ```powershell
   python bot.py
   ```

## 🔁 Работа 24/7 (Windows)

```powershell
powershell -ExecutionPolicy Bypass -File install_autostart.ps1
```

Скрипт создаёт задачу планировщика **IsadaMusicBot**: бот стартует при входе в Windows без окна,
`runner.pyw` обновляет yt-dlp, перезапускает бота при падении и раз в сутки. Лог — `bot.log`.

- Остановить: `Stop-ScheduledTask IsadaMusicBot`
- Запустить: `Start-ScheduledTask IsadaMusicBot`
- Убрать автозапуск: `Unregister-ScheduledTask IsadaMusicBot -Confirm:$false`

> Бот работает, пока компьютер включён и не спит.

## ☁️ Работа 24/7 на бесплатном сервере

Чтобы бот работал при выключенном компьютере, поставь его на бесплатный сервер с Ubuntu:

- **Oracle Cloud Always Free** — до 4 ядер и 24 ГБ памяти бесплатно навсегда;
- **Google Cloud Free Tier** — машина `e2-micro` в регионах `us-west1` / `us-central1` / `us-east1`.

Обоим нужна банковская карта для проверки при регистрации (деньги не списываются, если не выходить за бесплатные лимиты).

Создай сервер с **Ubuntu**, открой его консоль (кнопка SSH в браузере) и выполни одну команду:

```bash
curl -fsSL https://raw.githubusercontent.com/Maga123Magomed/isadamusic/main/deploy/install.sh | bash
```

Скрипт спросит токен бота и всё настроит сам: бот стартует при загрузке сервера,
перезапускается при сбоях и раз в сутки обновляет yt-dlp.

> ⚠️ Одновременно бот может работать только в одном месте. После запуска на сервере
> отключи его на компьютере: `Unregister-ScheduledTask IsadaMusicBot -Confirm:$false`
> и заверши процессы `bot.py`.

## ⚙️ Настройки (`bot.py`)

| Параметр | По умолчанию | Что делает |
|---|---|---|
| `MAX_DURATION` | 20 мин | максимальная длина трека |
| `SEARCH_RESULTS` | 5 | сколько вариантов показывать в поиске |
| `PREFETCH_TOP` | 5 | сколько вариантов качать заранее |

## ⚠️ Ограничения

- Telegram не даёт ботам отправлять файлы больше 50 МБ.
- Если YouTube перестал отдавать треки — обнови yt-dlp: `pip install -U "yt-dlp[default]"`.

## 📁 Структура

```
bot.py                 — сам бот
runner.pyw             — держит бота запущенным 24/7
install_autostart.ps1  — автозапуск через планировщик Windows
deploy/install.sh      — установка на Linux-сервер (24/7)
requirements.txt       — зависимости
.env.example           — образец файла с токеном
```
