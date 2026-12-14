"""Telegram Bot API and the authenticated local OpenCode V2 API."""

import asyncio
import base64
import json
import re
import shlex
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import uuid4

MAX_FILE = 20 * 1024 * 1024


class APIError(Exception):
    def __init__(self, service, status=None, retry_after=0):
        super().__init__(f"{service}: {'HTTP ' + str(status) if status else 'connection failed'}")
        self.status = status
        self.retry_after = retry_after


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def request(service, url, method, data=None, headers=None, limit=None):
    handlers = [NoRedirect()]
    if service == "OpenCode":
        handlers.append(ProxyHandler({}))
    opener = build_opener(*handlers)
    if data is not None and not isinstance(data, bytes):
        headers = {**(headers or {}), "Content-Type": "application/json"}
        data = json.dumps(data, ensure_ascii=False).encode()
    try:
        with opener.open(Request(url, data=data, headers=headers or {}, method=method),
                         timeout=40 if service == "Telegram" else 10) as response:
            if limit is not None:
                body = response.read(limit + 1)
                if not body or len(body) > limit:
                    raise APIError(service, 413)
                return body
            body = response.read()
            return json.loads(body) if body else {}
    except HTTPError as exc:
        with exc:
            try:
                pause = int(json.loads(exc.read(65536)).get("parameters", {}).get("retry_after", 0))
            except (ValueError, AttributeError, OSError):
                pause = 0
        raise APIError(service, exc.code, pause) from None
    except (OSError, URLError, ValueError):
        raise APIError(service) from None


def load_token(environ):
    if token := environ.get("TELEGRAM_BOT_TOKEN"):
        pass
    else:
        token = None
        for line in Path(environ["TELEGRAM_ENV_FILE"]).read_text().splitlines():
            match = re.match(r"\s*(?:export\s+)?CANDY_TELEGRAM_BOT_TOKEN\s*=\s*(.*)", line)
            if match:
                try:
                    token = shlex.split(match[1], comments=True)[0]
                except (ValueError, IndexError):
                    raise ValueError("Invalid Telegram token setting") from None
    if not token or not re.fullmatch(r"\d+:[A-Za-z0-9_-]+", token):
        raise ValueError("Invalid Telegram token")
    return token


def split_text(text):
    while text:
        units, newline = 0, 0
        for index, character in enumerate(text):
            units += 2 if ord(character) > 0xffff else 1
            if units > 4000:
                cut = newline if newline >= index // 2 else index
                yield text[:cut]
                text = text[cut:]
                break
            if character == "\n":
                newline = index + 1
        else:
            yield text
            return


RICH_MARKDOWN_SPAN = re.compile(
    r"(?P<fence>^ {0,3}(?:`{3,}|~{3,}))[^\n]*(?:\n[\s\S]*?(?:^(?P=fence)[`~]*[ \t]*$|\Z)|\Z)"
    r"|(?<!`)(?P<ticks>`+)(?!`)[\s\S]*?(?<!`)(?P=ticks)(?!`)"
    r"|(?<!\\)\\\((?P<inline>[^\n]+?)\\\)"
    r"|(?<!\\)\\\[(?P<block>[\s\S]+?)\\\]",
    re.MULTILINE,
)


def telegram_markdown(text):
    """Translate TeX math delimiters to Telegram's Rich Markdown syntax."""
    def replace(match):
        if match["inline"] is not None:
            return f"${match['inline'].strip()}$"
        if match["block"] is not None:
            return f"\n\n$${match['block'].strip()}$$\n\n"
        return match[0]

    return RICH_MARKDOWN_SPAN.sub(replace, text)


class Telegram:
    def __init__(self, token):
        self._token = token

    async def call(self, method, **body):
        return await self._post(method, body)

    async def _post(self, method, body, headers=None):
        result = await asyncio.to_thread(request, "Telegram",
                                         f"https://api.telegram.org/bot{self._token}/{method}",
                                         "POST", body, headers)
        if not result.get("ok"):
            raise APIError("Telegram", result.get("error_code"), result.get("parameters", {}).get("retry_after", 0))
        return result["result"]

    async def send_voice(self, target, audio, *, mp3=False):
        boundary = uuid4().hex
        parts = [
            f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n'
            f'{value if isinstance(value, (int, str)) else json.dumps(value)}\r\n'.encode()
            for key, value in target.items()
        ]
        filename, mime = ("meme.mp3", "audio/mpeg") if mp3 else ("reply.ogg", "audio/ogg")
        parts.extend([
            (f'--{boundary}\r\nContent-Disposition: form-data; name="voice"; filename="{filename}"\r\n'
             f'Content-Type: {mime}\r\n\r\n').encode(),
            audio, f'\r\n--{boundary}--\r\n'.encode(),
        ])
        return await self._post("sendVoice", b"".join(parts),
                                {"Content-Type": f"multipart/form-data; boundary={boundary}"})

    async def download(self, attachment):
        if (attachment.get("file_size") or 0) > MAX_FILE:
            raise APIError("Telegram", 413)
        file = await self.call("getFile", file_id=attachment["file_id"])
        path, size = file.get("file_path", ""), file.get("file_size")
        if not all(re.fullmatch(r"[A-Za-z0-9_.-]+", part) and part not in {".", ".."}
                   for part in path.split("/")) or (size or 0) > MAX_FILE:
            raise APIError("Telegram", 413)
        url = f"https://api.telegram.org/file/bot{self._token}/{path}"
        data = await asyncio.to_thread(request, "Telegram", url, "GET", limit=MAX_FILE)
        if size is not None and size != len(data):
            raise APIError("Telegram")
        return data

    async def send(self, target, text, *, rich=True, keyboard=None):
        if rich:
            try:
                return await self.call("sendRichMessage", **target,
                                       rich_message={"markdown": telegram_markdown(text)})
            except APIError as exc:
                if exc.status not in (400, 404):
                    raise
        body = {**target, "text": text, "link_preview_options": {"is_disabled": True}}
        if keyboard is not None:
            body["reply_markup"] = {"inline_keyboard": keyboard}
        return await self.call("sendMessage", **body)


class OpenCode:
    def __init__(self, registration):
        self.registration = registration

    def _call(self, path, method, data, directory):
        registration = json.loads(self.registration.read_text())
        url = urlsplit(registration["url"])
        if (url.scheme != "http" or url.hostname not in ("127.0.0.1", "::1", "localhost")
                or url.username or url.password):
            raise ValueError("OpenCode service must be on loopback")
        auth = base64.b64encode(f'opencode:{registration["password"]}'.encode()).decode()
        headers = {"Authorization": f"Basic {auth}"}
        if directory is not None:
            path += ("&" if "?" in path else "?") + urlencode({"location[directory]": str(directory)})
        return request("OpenCode", f"{url.scheme}://{url.netloc}/api{path}", method, data, headers)

    async def call(self, path, method="GET", data=None, directory=None):
        return await asyncio.to_thread(self._call, path, method, data, directory)
