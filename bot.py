"""
Telegram-бот для скачивания музыки. 🎀 Специально для Исады.

- Напиши название трека -> бот покажет 5 вариантов, выбираешь кнопкой -> получаешь трек.
- Скинь ссылку (YouTube, YouTube Music, SoundCloud и др., что поддерживает yt-dlp)
  -> бот сразу пришлёт трек.

Почему быстро:
- аудио отправляется как есть (M4A/MP3), без перекодирования;
- пока ты выбираешь трек из списка, бот уже качает первые варианты;
- уже отправленные треки запоминаются (file_id Telegram) и приходят мгновенно.
"""

import asyncio
import html
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from logging.handlers import RotatingFileHandler
from pathlib import Path

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ChatAction
from aiogram.exceptions import TelegramRetryAfter
from aiogram.filters import CommandStart, Command
from aiogram.types import (
    BotCommand,
    CallbackQuery,
    ChatMemberUpdated,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    Message,
)
from dotenv import load_dotenv
from yt_dlp import YoutubeDL

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")
BOT_TOKEN = os.getenv("BOT_TOKEN")
if not BOT_TOKEN:
    raise SystemExit("Не задан BOT_TOKEN. Создай файл .env (см. .env.example).")

MAX_FILE_SIZE = 50 * 1024 * 1024  # лимит Telegram Bot API на отправку файла
MAX_DURATION = 20 * 60            # не качаем аудио длиннее 20 минут
SEARCH_RESULTS = 5
PREFETCH_TOP = 5                  # сколько результатов поиска качать заранее
PREFETCH_TTL = 15 * 60            # через сколько секунд удалять скачанные заранее файлы
CACHE_FILE = BASE_DIR / "sent_cache.json"
URL_RE = re.compile(r"https?://\S+")
YT_ID_RE = re.compile(r"(?:v=|youtu\.be/|shorts/|embed/|live/)([A-Za-z0-9_-]{11})")

_handlers = [RotatingFileHandler(BASE_DIR / "bot.log", maxBytes=2_000_000, backupCount=2, encoding="utf-8")]
if sys.stderr:
    _handlers.append(logging.StreamHandler())
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=_handlers)
log = logging.getLogger("music-bot")

bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode="HTML"))
dp = Dispatcher()

# результаты поиска: короткий id -> трек (callback_data ограничен 64 байтами)
search_cache: dict[str, dict] = {}
# загрузки в процессе / готовые: ключ трека -> asyncio.Task
downloads: dict[str, asyncio.Task] = {}
# не больше 6 загрузок одновременно
download_semaphore = asyncio.Semaphore(6)


# ---------- кэш уже отправленных треков (мгновенная повторная отправка) ----------

def _load_cache() -> dict:
    try:
        return json.loads(CACHE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


sent_cache: dict[str, dict] = _load_cache()


def _save_cache():
    tmp = CACHE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(sent_cache, ensure_ascii=False), encoding="utf-8")
    tmp.replace(CACHE_FILE)


def track_key(url: str) -> str:
    m = YT_ID_RE.search(url)
    return f"yt:{m.group(1)}" if m else url.split("#")[0]


def canonical_url(url: str) -> str:
    m = YT_ID_RE.search(url)
    return f"https://www.youtube.com/watch?v={m.group(1)}" if m else url


# ---------- yt-dlp ----------
# Каждый рабочий поток держит свой готовый YoutubeDL: он кэширует плеер YouTube
# и решённые JS-проверки, поэтому повторные загрузки идут на ~2 секунды быстрее.

AUDIO_DIR = BASE_DIR / "audio_cache"
AUDIO_DIR.mkdir(exist_ok=True)
executor = ThreadPoolExecutor(max_workers=6, thread_name_prefix="ytdlp")
_tls = threading.local()


def _duration_filter(info, *, incomplete=False):
    d = info.get("duration")
    if d and d > MAX_DURATION:
        return f"Трек слишком длинный ({d // 60} мин), лимит {MAX_DURATION // 60} мин."
    return None


def _ydl_search() -> YoutubeDL:
    if not hasattr(_tls, "search"):
        _tls.search = YoutubeDL({
            "quiet": True, "no_warnings": True, "extract_flat": True,
            "skip_download": True, "logger": log,
        })
    return _tls.search


def _ydl_download() -> YoutubeDL:
    if not hasattr(_tls, "download"):
        _tls.download = YoutubeDL({
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
            "noplaylist": True,
            # M4A/MP3 Telegram играет сам — качаем их и ничего не перекодируем
            "format": "bestaudio[ext=m4a]/bestaudio[ext=mp3]/bestaudio/best",
            "outtmpl": str(AUDIO_DIR / "%(extractor)s_%(id)s.%(ext)s"),
            "match_filter": _duration_filter,
            "concurrent_fragment_downloads": 4,
            "logger": log,
        })
    return _tls.download


_search_memo: dict[str, tuple[float, list[dict]]] = {}


def _search(query: str) -> list[dict]:
    memo_key = " ".join(query.lower().split())
    hit = _search_memo.get(memo_key)
    if hit and time.time() - hit[0] < 6 * 3600:
        return hit[1]
    results = _search_raw(query)
    _search_memo[memo_key] = (time.time(), results)
    if len(_search_memo) > 500:
        _search_memo.pop(next(iter(_search_memo)))
    return results


def _search_raw(query: str) -> list[dict]:
    info = _ydl_search().extract_info(f"ytsearch{SEARCH_RESULTS * 2}:{query}", download=False)
    results = []
    for e in info.get("entries") or []:
        if not e:
            continue
        url = e.get("url") or f"https://www.youtube.com/watch?v={e.get('id')}"
        results.append({
            "title": e.get("title") or "Без названия",
            "url": url,
            "duration": e.get("duration"),
            "uploader": e.get("uploader") or e.get("channel") or "",
        })
    return results


def _fetch_thumb(info: dict, path: Path) -> str | None:
    """Маленькая обложка (Telegram принимает JPEG до 320px и 200 КБ)."""
    if path.exists():
        return str(path)
    urls = []
    if info.get("extractor_key") == "Youtube" and info.get("id"):
        urls.append(f"https://i.ytimg.com/vi/{info['id']}/mqdefault.jpg")
    thumbs = [t for t in info.get("thumbnails") or [] if t.get("url")]
    small = [t for t in thumbs if (t.get("width") or 0) and t["width"] <= 400]
    urls += [t["url"] for t in (small or thumbs[-1:])]
    for u in urls:
        try:
            with urllib.request.urlopen(u, timeout=5) as r:
                data = r.read(200 * 1024 + 1)
            if len(data) <= 200 * 1024 and data[:3] == b"\xff\xd8\xff":
                path.write_bytes(data)
                return str(path)
        except Exception:
            continue
    return None


def _download(url: str) -> dict:
    info = _ydl_download().extract_info(url, download=True)
    if info.get("_type") == "playlist":
        entries = [e for e in info.get("entries") or [] if e]
        if not entries:
            raise RuntimeError("Не удалось найти трек по ссылке.")
        info = entries[0]

    reqs = info.get("requested_downloads") or []
    audio = Path(reqs[0]["filepath"]) if reqs and reqs[0].get("filepath") else None
    if not audio or not audio.exists():
        raise RuntimeError("Не удалось скачать аудио.")
    if audio.suffix.lower() not in (".m4a", ".mp3"):
        # редкий случай (например opus/webm) — тогда быстро перегоняем в mp3
        mp3 = audio.with_suffix(".mp3")
        subprocess.run(
            ["ffmpeg", "-loglevel", "error", "-y", "-i", str(audio), "-vn", "-b:a", "192k", str(mp3)],
            check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        audio.unlink(missing_ok=True)
        audio = mp3

    return {
        "path": str(audio),
        "thumb": _fetch_thumb(info, audio.with_suffix(".jpg")),
        "title": info.get("track") or info.get("title") or "audio",
        "performer": info.get("artist") or info.get("uploader") or info.get("channel") or "",
        "duration": int(info.get("duration") or 0),
    }


async def run_in_pool(fn, *args):
    return await asyncio.get_running_loop().run_in_executor(executor, fn, *args)


# ---------- загрузки с предзагрузкой ----------

async def _download_task(url: str) -> dict:
    async with download_semaphore:
        return await run_in_pool(_download, url)


def start_download(url: str) -> asyncio.Task:
    """Запускает загрузку (или возвращает уже идущую/готовую)."""
    key = track_key(url)
    task = downloads.get(key)
    if task and not (task.done() and (task.cancelled() or task.exception())):
        if not task.done() or Path(task.result()["path"]).exists():
            return task
    task = asyncio.create_task(_download_task(canonical_url(url)))
    task.add_done_callback(lambda t: t.cancelled() or t.exception())  # не терять ошибки
    downloads[key] = task
    return task


async def cleanup_loop():
    """Удаляет скачанные файлы старше PREFETCH_TTL (отправленные всё равно в кэше Telegram)."""
    while True:
        await asyncio.sleep(300)
        now = time.time()
        for p in AUDIO_DIR.iterdir():
            try:
                if now - p.stat().st_mtime > PREFETCH_TTL:
                    p.unlink()
            except OSError:
                pass
        for k, t in list(downloads.items()):
            if t.done() and (t.cancelled() or t.exception() or not Path(t.result()["path"]).exists()):
                downloads.pop(k, None)


# ---------- библиотека: заранее загруженные треки ----------
# Популярные треки из чартов заранее качаются и загружаются в приватный канал-хранилище.
# Telegram хранит их у себя, и бот потом пересылает их мгновенно по file_id —
# так же устроены большие музыкальные боты.

SETTINGS_FILE = BASE_DIR / "settings.json"
CHART_REFRESH = 12 * 3600
CHART_SOURCES = [
    # Apple Music: топ-100 России
    ("apple", "https://rss.applemarketingtools.com/api/v2/ru/music/most-played/100/songs.json"),
    # Deezer: мировой топ-100
    ("deezer", "https://api.deezer.com/chart/0/tracks?limit=100"),
]


def _load_settings() -> dict:
    try:
        return json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


settings: dict = _load_settings()
settings.setdefault("warmed", {})
warm_now = asyncio.Event()


def _save_settings():
    tmp = SETTINGS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(settings, ensure_ascii=False), encoding="utf-8")
    tmp.replace(SETTINGS_FILE)


def norm_tokens(text: str) -> list[str]:
    return re.sub(r"[^\w]+", " ", text.lower().replace("ё", "е")).split()


def lib_search(query: str, limit: int = SEARCH_RESULTS) -> list[tuple[str, dict]]:
    """Мгновенный поиск по уже загруженным трекам."""
    q = norm_tokens(query)
    if not q:
        return []
    found = []
    for key, v in sent_cache.items():
        hay = norm_tokens(f"{v.get('performer', '')} {v.get('title', '')}")
        if all(any(h.startswith(t) for h in hay) for t in q):
            exact = sum(t in hay for t in q)
            found.append((exact, v.get("ts", 0), key, v))
    found.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return [(k, v) for _, _, k, v in found[:limit]]


def key_to_url(key: str) -> str:
    return f"https://www.youtube.com/watch?v={key[3:]}" if key.startswith("yt:") else key


def _fetch_json(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception:
            if attempt == 2:
                raise
            time.sleep(3)


def _fetch_charts() -> list[tuple[str, str]]:
    tracks, seen = [], set()
    for name, url in CHART_SOURCES:
        try:
            data = _fetch_json(url)
            if name == "apple":
                items = [(r["artistName"], r["name"]) for r in data["feed"]["results"]]
            else:
                items = [(r["artist"]["name"], r["title"]) for r in data["data"]]
        except Exception:
            log.warning("чарт %s сейчас недоступен", name)
            continue
        for artist, title in items:
            n = " ".join(norm_tokens(f"{artist} {title}"))
            if n and n not in seen:
                seen.add(n)
                tracks.append((artist, title))
    return tracks


def _search_one(query: str) -> str | None:
    info = _ydl_search().extract_info(f"ytsearch3:{query}", download=False)
    for e in info.get("entries") or []:
        if e and e.get("id") and (e.get("duration") or 0) <= MAX_DURATION:
            return f"https://www.youtube.com/watch?v={e['id']}"
    return None


async def upload_to_storage(track: dict, title: str, performer: str) -> str | None:
    chat_id = settings.get("storage_chat_id")
    if not chat_id:
        return None
    ext = Path(track["path"]).suffix
    for attempt in range(3):
        try:
            sent = await bot.send_audio(
                chat_id,
                audio=FSInputFile(track["path"], filename=f"{performer} - {title}{ext}"),
                title=title[:64],
                performer=performer[:64],
                duration=track["duration"] or None,
                thumbnail=FSInputFile(track["thumb"]) if track["thumb"] else None,
                disable_notification=True,
            )
            return sent.audio.file_id if sent.audio else None
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after + 1)
    return None


async def warm_library():
    """Раз в 12 часов догружает в хранилище новые треки из чартов (если PRELOAD_CHARTS=1)."""
    if os.getenv("PRELOAD_CHARTS", "0") != "1":
        return
    while True:
        if settings.get("storage_chat_id"):
            try:
                charts = await run_in_pool(_fetch_charts)
                added = 0
                for artist, title in charts:
                    n = " ".join(norm_tokens(f"{artist} {title}"))
                    if settings["warmed"].get(n) in sent_cache:
                        continue
                    try:
                        url = await run_in_pool(_search_one, f"{artist} - {title}")
                        if not url:
                            continue
                        key = track_key(url)
                        if key not in sent_cache:
                            track = await start_download(url)
                            if os.path.getsize(track["path"]) > MAX_FILE_SIZE:
                                continue
                            file_id = await upload_to_storage(track, title, artist)
                            if not file_id:
                                continue
                            sent_cache[key] = {"file_id": file_id, "title": title,
                                               "performer": artist, "ts": int(time.time())}
                            _save_cache()
                            added += 1
                            await asyncio.sleep(3)  # бережём лимиты Telegram
                        settings["warmed"][n] = key
                        _save_settings()
                    except Exception:
                        log.warning("не удалось загрузить в библиотеку: %s - %s", artist, title)
                log.info("библиотека обновлена: +%d, всего %d треков", added, len(sent_cache))
            except Exception:
                log.exception("ошибка обновления библиотеки")
        try:
            await asyncio.wait_for(warm_now.wait(), timeout=CHART_REFRESH)
        except asyncio.TimeoutError:
            pass
        warm_now.clear()


def _index_audio(message: Message) -> str | None:
    """Добавляет аудио из канала-хранилища в библиотеку. Возвращает ключ или None (дубль)."""
    a = message.audio
    title = a.title or (Path(a.file_name).stem if a.file_name else "") or "Без названия"
    performer = a.performer or ""
    name = " ".join(norm_tokens(f"{performer} {title}"))
    by_name = settings.setdefault("by_name", {})
    if name and by_name.get(name) in sent_cache:
        return None
    key = f"tg:{a.file_unique_id}"
    sent_cache[key] = {"file_id": a.file_id, "title": title, "performer": performer,
                       "ts": int(time.time())}
    if name:
        by_name[name] = key
    return key


_index_dirty = False


async def _flush_index():
    global _index_dirty
    await asyncio.sleep(5)  # пачкой, чтобы не писать файл на каждый трек
    if _index_dirty:
        _index_dirty = False
        _save_cache()
        _save_settings()
        log.info("библиотека: %d треков", len(sent_cache))


@dp.channel_post(F.audio)
async def on_storage_audio(message: Message):
    """Всё, что попадает в канал-хранилище (пересылка из других каналов, импорт), — в библиотеку."""
    global _index_dirty
    if message.chat.id != settings.get("storage_chat_id"):
        return
    if _index_audio(message):
        if not _index_dirty:
            _index_dirty = True
            asyncio.create_task(_flush_index())


@dp.message(F.audio & (F.chat.type == "private"))
async def on_private_audio(message: Message):
    """Прислала трек боту — копируем его в хранилище (внутри Telegram, без скачивания)."""
    storage = settings.get("storage_chat_id")
    if not storage:
        await message.answer("🥺 Сначала подключи канал-хранилище: добавь меня туда администратором 💕")
        return
    await message.copy_to(storage, disable_notification=True)
    await message.answer("💾 Сохранила в библиотеку — теперь этот трек будет находиться мгновенно ⚡")


@dp.my_chat_member(F.chat.type == "channel")
async def on_channel_admin(event: ChatMemberUpdated):
    """Бота сделали админом канала — этот канал становится хранилищем библиотеки."""
    if event.new_chat_member.status != "administrator":
        return
    owner = settings.get("storage_owner")
    if owner and owner != event.from_user.id:
        return
    settings["storage_chat_id"] = event.chat.id
    settings["storage_owner"] = event.from_user.id
    _save_settings()
    log.info("хранилище: канал %s", event.chat.id)
    try:
        await bot.send_message(
            event.chat.id,
            "🎀 <b>Музыкальная библиотека Исады</b>\n\n"
            "Здесь хранятся треки библиотеки — благодаря им бот присылает музыку мгновенно ⚡\n"
            "Пересылайте сюда музыку из других каналов — бот запомнит каждый трек 🎶\n"
            "<i>Канал можно убрать в архив и выключить уведомления 💕</i>",
        )
        await bot.send_message(
            event.from_user.id,
            "⚡ Ура! Канал подключён как хранилище.\n\n"
            "Пересылай туда музыку из любых каналов (или присылай треки мне) — "
            "всё, что попадёт в хранилище, будет находиться и приходить мгновенно 💗",
        )
    except Exception:
        pass
    warm_now.set()


# ---------- оформление ----------

NUM = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣"]
LINE = "┈┈┈┈┈┈┈ ♡ ┈┈┈┈┈┈┈"

BOT_DESCRIPTION = (
    "🎀 Специально для Исады 🎀\n\n"
    "Твой личный музыкальный уголок 💗\n"
    "Напиши название песни или пришли ссылку — "
    "и я принесу тебе трек с обложкой ✨"
)
BOT_SHORT_DESCRIPTION = "🎀 Специально для Исады · любая музыка в один клик 💗"

FOOTER = "<i>🎀 специально для Исады</i>"


def fmt_duration(sec) -> str:
    if not sec:
        return "--:--"
    sec = int(sec)
    return f"{sec // 60}:{sec % 60:02d}"


def make_caption(title: str, performer: str) -> str:
    caption = f"🎶 <b>{html.escape(title)}</b>\n"
    if performer:
        caption += f"🎤 {html.escape(performer)}\n"
    return (caption + f"\n{FOOTER}")[:1024]


async def keep_uploading(chat_id: int):
    """Показывает «отправляет аудио...» в шапке чата, пока трек готовится."""
    try:
        while True:
            await bot.send_chat_action(chat_id, ChatAction.UPLOAD_VOICE)
            await asyncio.sleep(4)
    except asyncio.CancelledError:
        pass
    except Exception:
        pass


async def send_track(message: Message, url: str):
    key = track_key(url)

    # 1) уже отправляли — приходит мгновенно
    cached = sent_cache.get(key)
    if cached:
        try:
            await message.answer_audio(
                audio=cached["file_id"],
                caption=make_caption(cached["title"], cached["performer"]),
            )
            return
        except Exception:
            log.warning("file_id устарел, качаю заново: %s", key)
            sent_cache.pop(key, None)

    task = start_download(url)
    status = None
    if not task.done():
        status = await message.answer("💿 <i>Скачиваю твой трек...</i> 🎧")
    action = asyncio.create_task(keep_uploading(message.chat.id))
    try:
        track = await task

        if os.path.getsize(track["path"]) > MAX_FILE_SIZE:
            text = ("🥺 Ой, этот файл больше 50 МБ — Telegram не разрешает мне его отправить.\n"
                    "Попробуй другую версию трека 💕")
            await (status.edit_text(text) if status else message.answer(text))
            return

        ext = Path(track["path"]).suffix
        sent = await message.answer_audio(
            audio=FSInputFile(track["path"], filename=f"{track['title']}{ext}"),
            title=track["title"][:64],
            performer=track["performer"][:64],
            duration=track["duration"] or None,
            thumbnail=FSInputFile(track["thumb"]) if track["thumb"] else None,
            caption=make_caption(track["title"], track["performer"]),
        )
        if status:
            await status.delete()
        if sent.audio:
            sent_cache[key] = {
                "file_id": sent.audio.file_id,
                "title": track["title"],
                "performer": track["performer"],
                "ts": int(time.time()),
            }
            _save_cache()
    except Exception as e:
        log.exception("download failed: %s", url)
        text = str(e)
        if "слишком длинный" in text:
            msg = f"🥺 {html.escape(text.split('ERROR:')[-1].strip())}"
        else:
            msg = ("🥺 Не получилось скачать этот трек...\n"
                   "Проверь ссылку или выбери другой вариант 💕")
        await (status.edit_text(msg) if status else message.answer(msg))
    finally:
        action.cancel()


# ---------- handlers ----------

@dp.message(CommandStart())
async def cmd_start(message: Message):
    name = html.escape(message.from_user.first_name or "солнышко")
    await message.answer(
        f"🌸 <b>Привет, {name}!</b> 🌸\n"
        f"{LINE}\n"
        "Это твой личный музыкальный бот 💗\n"
        "<b>🎀 Специально для Исады 🎀</b>\n"
        f"{LINE}\n\n"
        "✨ <b>Как пользоваться:</b>\n\n"
        "🔎 Напиши <b>название песни</b> или исполнителя —\n"
        "     я покажу варианты, а ты выберешь нужный\n\n"
        "🔗 Или пришли <b>ссылку</b> на трек\n"
        "     <i>(YouTube, YouTube Music, SoundCloud…)</i> —\n"
        "     и я сразу пришлю его 🎧\n\n"
        "Приятного прослушивания 💕"
    )


@dp.message(Command("help"))
async def cmd_help(message: Message):
    await message.answer(
        "💡 <b>Подсказка</b>\n"
        f"{LINE}\n"
        "🎵 <code>Miyagi Captain</code> — поиск по названию\n"
        "🔗 <code>https://youtu.be/...</code> — скачать по ссылке\n\n"
        "Треки до 20 минут и до 50 МБ 🌷\n\n"
        f"{FOOTER}"
    )


@dp.message(F.text & F.text.regexp(URL_RE))
async def handle_link(message: Message):
    url = URL_RE.search(message.text).group(0)
    await send_track(message, url)


# запросы для старых кнопок «другие варианты»: короткий id -> текст запроса
more_queries: dict[str, str] = {}


def render_results(query: str, items: list[dict]) -> tuple[str, InlineKeyboardMarkup]:
    """Один общий список: сначала треки из библиотеки, потом с YouTube."""
    q = html.escape(query)
    buttons, lines = [], []
    for i, r in enumerate(items[:SEARCH_RESULTS]):
        sk = uuid.uuid4().hex[:12]
        search_cache[sk] = r
        who_plain = r.get("uploader") or ""
        dur = f" · {fmt_duration(r['duration'])}" if r.get("duration") else ""
        label = f"{NUM[i]} {who_plain} — {r['title']}" if r.get("lib") and who_plain else f"{NUM[i]} {r['title']}"
        if len(label) > 52:
            label = label[:51] + "…"
        buttons.append([InlineKeyboardButton(text=label + dur, callback_data=f"dl:{sk}")])
        who = f" — <i>{html.escape(who_plain)}</i>" if who_plain else ""
        code = f"  <code>{fmt_duration(r['duration'])}</code>" if r.get("duration") else ""
        lines.append(f"{NUM[i]} <b>{html.escape(r['title'])}</b>{who}{code}")
    while len(search_cache) > 2000:
        search_cache.pop(next(iter(search_cache)))
    text = (f"🎀 <b>Нашла для тебя по запросу «{q}»:</b>\n{LINE}\n\n"
            + "\n\n".join(lines)
            + f"\n\n{LINE}\n💗 <i>Выбери трек кнопкой ниже</i>")
    return text, InlineKeyboardMarkup(inline_keyboard=buttons)


@dp.message(F.text & ~F.text.startswith("/"))
async def handle_query(message: Message):
    await search_and_show(message, message.text.strip())


@dp.callback_query(F.data.startswith("more:"))
async def handle_more(call: CallbackQuery):
    query = more_queries.get(call.data[5:])
    if not query:
        await call.answer("Запрос устарел, напиши его ещё раз 💕", show_alert=True)
        return
    await call.answer("🔎 Ищу...")
    await search_and_show(call.message, query)


@dp.message(Command("library"))
async def cmd_library(message: Message):
    storage = "подключено ✅" if settings.get("storage_chat_id") else "не подключено ❌"
    await message.answer(
        f"📚 <b>Библиотека</b>\n{LINE}\n"
        f"Треков, которые приходят мгновенно: <b>{len(sent_cache)}</b>\n"
        f"Хранилище: {storage}\n\n{FOOTER}"
    )


NOISE_WORDS = set("official video audio music clip lyric lyrics lyricvideo visualizer hd hq 4k mv "
                  "премьера клип клипа официальный официальное видео аудио текст песни трек "
                  "feat ft prod topic vevo".split())


def is_same_track(r: dict, seen_names: set[str]) -> bool:
    """YouTube-результат — тот же трек, что уже есть из библиотеки (без ремиксов и т.п.)."""
    yt = set(norm_tokens(r["title"])) | set(norm_tokens(r.get("uploader", "")))
    yt_title = {t for t in norm_tokens(r["title"]) if not t.isdigit()} - NOISE_WORDS
    for n in seen_names:
        lib = set(n.split())
        if lib and lib <= yt and not (yt_title - lib):
            return True
    return False


async def search_and_show(message: Message, query: str):
    q = html.escape(query)
    no_preview = LinkPreviewOptions(is_disabled=True)

    # 1) библиотека — мгновенно
    items = [{"title": v["title"], "url": key_to_url(k), "duration": v.get("duration"),
              "uploader": v.get("performer", ""), "lib": True}
             for k, v in lib_search(query)]
    if items:
        text, kb = render_results(query, items)
        status = await message.answer(text, reply_markup=kb, link_preview_options=no_preview)
    else:
        status = await message.answer(f"🔎 <i>Ищу для тебя «{q}»...</i> ✨")
    await bot.send_chat_action(message.chat.id, ChatAction.TYPING)

    # 2) добираем до 5 песен с YouTube
    if len(items) < SEARCH_RESULTS:
        try:
            results = await run_in_pool(_search, query)
        except Exception:
            log.exception("search failed")
            results = []
        seen = {track_key(i["url"]) for i in items}
        seen_names = {" ".join(norm_tokens(f"{i['uploader']} {i['title']}")) for i in items}
        for r in results:
            if len(items) >= SEARCH_RESULTS:
                break
            key = track_key(r["url"])
            if key in seen:
                continue
            # тот же трек уже есть из библиотеки — не дублируем
            if is_same_track(r, seen_names):
                continue
            seen.add(key)
            items.append(r)
            if key not in sent_cache:
                start_download(r["url"])  # пока она выбирает — уже качаем

    if not items:
        await status.edit_text(
            f"🙈 По запросу «{q}» ничего не нашлось...\n"
            "Попробуй написать по-другому 💭"
        )
        return

    text, kb = render_results(query, items)
    try:
        await status.edit_text(text, reply_markup=kb, link_preview_options=no_preview)
    except Exception:
        pass  # список не изменился


@dp.callback_query(F.data.startswith("dl:"))
async def handle_choice(call: CallbackQuery):
    item = search_cache.get(call.data[3:])
    if not item:
        await call.answer("Результаты устарели, поищи ещё раз 💕", show_alert=True)
        return
    await call.answer(f"🎧 {item['title'][:50]}")
    await send_track(call.message, item["url"])


async def setup_profile():
    """Описание, короткое описание и меню команд бота."""
    try:
        await bot.set_my_description(BOT_DESCRIPTION)
        await bot.set_my_short_description(BOT_SHORT_DESCRIPTION)
        await bot.set_my_commands([
            BotCommand(command="start", description="🌸 Начать"),
            BotCommand(command="help", description="💡 Как пользоваться"),
            BotCommand(command="library", description="📚 Библиотека"),
        ])
    except Exception:
        log.exception("не удалось обновить профиль бота")


async def main():
    if not shutil.which("ffmpeg"):
        log.warning("ffmpeg не найден в PATH — редкие форматы не будут конвертироваться")
    await setup_profile()
    asyncio.create_task(cleanup_loop())
    executor.submit(_ydl_download)  # прогреваем заранее
    asyncio.create_task(warm_library())
    log.info("Бот запущен")
    await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())


if __name__ == "__main__":
    asyncio.run(main())
