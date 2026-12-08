"""
Импорт музыки из других Telegram-каналов в библиотеку бота — БЕЗ скачивания.

Треки пересылаются внутри Telegram (сервер → сервер) из указанных каналов
в твой канал-хранилище, а бот сам заносит каждый в библиотеку.

Нужно один раз:
1. На https://my.telegram.org → API development tools создать приложение
   и вписать в .env:  API_ID=...  и  API_HASH=...
2. Бот уже должен быть админом канала-хранилища (появится settings.json).

Запуск:
    python import_channels.py @music_channel1 @music_channel2 --limit 1000

При первом запуске Telegram попросит номер телефона и код входа — их вводишь ты сама
в этом окне. Сессия сохраняется в importer.session (никому не передавай этот файл!).
"""

import argparse
import asyncio
import json
import os
import re
from pathlib import Path

from dotenv import load_dotenv
from telethon import TelegramClient
from telethon.errors import ChatForwardsRestrictedError, FloodWaitError
from telethon.tl.types import InputMessagesFilterMusic

BASE = Path(__file__).resolve().parent
load_dotenv(BASE / ".env")
STATE_FILE = BASE / "import_state.json"
BATCH = 50


def norm(text: str) -> str:
    return " ".join(re.sub(r"[^\w]+", " ", text.lower().replace("ё", "е")).split())


def load_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


async def main():
    ap = argparse.ArgumentParser(description="Импорт музыки из каналов в библиотеку бота")
    ap.add_argument("channels", nargs="+", help="каналы: @username или ссылка t.me/...")
    ap.add_argument("--limit", type=int, default=1000, help="сколько последних треков брать из каждого канала")
    args = ap.parse_args()

    api_id, api_hash = os.getenv("API_ID"), os.getenv("API_HASH")
    if not api_id or not api_hash:
        raise SystemExit("Впиши API_ID и API_HASH в .env (см. инструкцию в начале файла).")
    storage_id = load_json(BASE / "settings.json").get("storage_chat_id")
    if not storage_id:
        raise SystemExit("Сначала добавь бота администратором в канал-хранилище.")

    state = load_json(STATE_FILE)          # канал -> последний импортированный id сообщения
    seen = set(state.get("_names", []))    # уже импортированные «исполнитель название»

    client = TelegramClient(str(BASE / "importer"), int(api_id), api_hash)
    client.flood_sleep_threshold = 24 * 3600   # при лимитах Telegram просто ждём
    await client.start()
    await client.get_dialogs()                  # чтобы найти приватный канал-хранилище
    storage = await client.get_input_entity(storage_id)

    total = 0
    for ch in args.channels:
        ch = ch.replace("https://", "").replace("t.me/", "").strip("/")
        try:
            source = await client.get_entity(ch)
        except Exception as e:
            print(f"❌ {ch}: канал не найден ({e})")
            continue
        last_id = state.get(str(source.id), 0)
        batch, newest, count = [], last_id, 0
        print(f"🎶 {ch}: ищу треки...")

        async for msg in client.iter_messages(source, limit=args.limit, filter=InputMessagesFilterMusic,
                                              min_id=last_id):
            newest = max(newest, msg.id)
            f = msg.file
            if not f or not f.duration or f.duration > 20 * 60:
                continue
            name = norm(f"{f.performer or ''} {f.title or f.name or ''}")
            if not name or name in seen:
                continue
            seen.add(name)
            batch.append(msg.id)
            if len(batch) >= BATCH:
                count += await forward(client, storage, source, batch)
                batch = []
        if batch:
            count += await forward(client, storage, source, batch)

        state[str(source.id)] = newest
        state["_names"] = sorted(seen)
        STATE_FILE.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        print(f"✅ {ch}: добавлено {count} треков")
        total += count

    print(f"\n💗 Готово! В библиотеку добавлено {total} треков.")
    await client.disconnect()


async def forward(client, storage, source, ids) -> int:
    ids = sorted(ids)
    try:
        await client.forward_messages(storage, ids, source, drop_author=True, silent=True)
    except ChatForwardsRestrictedError:
        print("   ⚠️ в этом канале запрещена пересылка — пропускаю")
        return 0
    except FloodWaitError as e:
        await asyncio.sleep(e.seconds + 1)
        return await forward(client, storage, source, ids)
    await asyncio.sleep(3)
    return len(ids)


if __name__ == "__main__":
    asyncio.run(main())
