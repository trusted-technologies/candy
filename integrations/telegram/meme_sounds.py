"""Russian meme clip search through the DankMachine public API."""

import asyncio
import json
import re
from urllib.parse import urlencode

from transport import request


ORIGIN = "https://dankmachine.com"
HEADERS = {"User-Agent": "CandyTelegram/1.0", "Accept": "*/*"}
COMMAND = re.compile(
    r"(?:(?:/звук|/sound)(?:@\w+)?|(?:скинь|кинь|пришли|отправь)\s+"
    r"(?:мемный\s+)?звук)\s*[:—-]?\s+(.+)", re.IGNORECASE,
)


def sound_query(message, bot_username):
    text = (message.get("text") or "").strip()
    text = re.sub(rf"(?<!\w)@{re.escape(bot_username)}(?!\w)", "", text).strip()
    match = COMMAND.fullmatch(text)
    if match:
        return match[1].strip(" «»\"“”")
    return None


def words(text):
    return re.findall(r"[^\W_]+", text.casefold().replace("ё", "е"))


async def find_sound(query):
    terms = words(query)
    if not terms or len(query) > 100:
        return None
    data = await asyncio.to_thread(request, "DankMachine",
                                   f"{ORIGIN}/api/v1/search?{urlencode({'q': query})}", "GET",
                                   headers=HEADERS, limit=262144)
    best = None
    best_score = 0
    for item in json.loads(data).get("sounds", []):
        slug = item.get("slug", "")
        if not re.fullmatch(r"[a-z0-9-]+", slug):
            continue
        title = item["title"]
        names = [words(name) for name in [title, *item.get("aliases", [])]]
        if not any(re.search(r"[а-яё]", name, re.I) for name in [title, *item.get("aliases", [])]):
            continue
        score = 2 if terms in names else int(any(set(terms) <= set(name) for name in names))
        if score > best_score:
            best, best_score = slug, score
    if best:
        return await asyncio.to_thread(request, "DankMachine",
                                       f"{ORIGIN}/api/v1/sounds/{best}/download", "GET",
                                       headers=HEADERS, limit=2 * 1024 * 1024)
    return None
