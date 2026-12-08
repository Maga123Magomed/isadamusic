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
from aiogram.filters import CommandStart, Command
from aiogram.types import (
    BotCommand,
    CallbackQuery,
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


def _search(query: str) -> list[dict]:
    info = _ydl_search().extract_info(f"ytsearch{SEARCH_RESULTS}:{query}", download=False)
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


@dp.message(F.text & ~F.text.startswith("/"))
async def handle_query(message: Message):
    query = message.text.strip()
    q = html.escape(query)
    status = await message.answer(f"🔎 <i>Ищу для тебя «{q}»...</i> ✨")
    await bot.send_chat_action(message.chat.id, ChatAction.TYPING)
    try:
        results = await run_in_pool(_search, query)
    except Exception:
        log.exception("search failed")
        await status.edit_text("🥺 Что-то пошло не так при поиске, попробуй ещё разок 💕")
        return

    if not results:
        await status.edit_text(
            f"🙈 По запросу «{q}» ничего не нашлось...\n"
            "Попробуй написать по-другому 💭"
        )
        return

    # пока она выбирает — уже качаем первые варианты
    for r in results[:PREFETCH_TOP]:
        if track_key(r["url"]) not in sent_cache:
            start_download(r["url"])

    buttons = []
    lines = []
    for i, r in enumerate(results):
        key = uuid.uuid4().hex[:12]
        search_cache[key] = r
        dur = fmt_duration(r["duration"])
        label = f"{NUM[i]} {r['title']}"
        if len(label) > 52:
            label = label[:51] + "…"
        buttons.append([InlineKeyboardButton(text=f"{label} · {dur}", callback_data=f"dl:{key}")])
        who = f" — <i>{html.escape(r['uploader'])}</i>" if r["uploader"] else ""
        lines.append(f"{NUM[i]} <b>{html.escape(r['title'])}</b>{who}  <code>{dur}</code>")

    # чтобы кэш не рос бесконечно
    while len(search_cache) > 2000:
        search_cache.pop(next(iter(search_cache)))

    await status.edit_text(
        f"🎀 <b>Нашла для тебя по запросу «{q}»:</b>\n"
        f"{LINE}\n\n"
        + "\n\n".join(lines)
        + f"\n\n{LINE}\n💗 <i>Выбери трек кнопкой ниже</i>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )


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
        ])
    except Exception:
        log.exception("не удалось обновить профиль бота")


async def main():
    if not shutil.which("ffmpeg"):
        log.warning("ffmpeg не найден в PATH — редкие форматы не будут конвертироваться")
    await setup_profile()
    asyncio.create_task(cleanup_loop())
    executor.submit(_ydl_download)  # прогреваем заранее
    log.info("Бот запущен")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
