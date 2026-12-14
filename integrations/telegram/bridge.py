#!/usr/bin/env python3
"""Telegram transport for Candy's single conversation."""

import asyncio
import contextlib
import fcntl
import hashlib
import json
import logging
import os
import re
import stat
from pathlib import Path
from urllib.parse import urlencode

from forms import Forms
from meme_sounds import find_sound, sound_query
from messages import TurnEnd, accepted, addressed, find_turn, is_boundary, prepare, reply_target, sender, thread
from state import Store
from transport import APIError, OpenCode, Telegram, load_token, split_text
from voice import synthesize, voice_requested

ORIGIN_RECEIPT = "Отчёт отправлен в выбранный чат."
NO_ANSWER = "Не удалось получить отдельный текстовый ответ. Проверь текущую сессию OpenCode."
PROMPT_REMOVED = "OpenCode больше не видит этот запрос: он был отменён или удалён из сессии."


class PromptUnavailable(Exception):
    pass


def ids(name):
    return {int(item) for item in os.environ.get(name, "").split(",") if item.strip()}


def boundary_for_input(message):
    return is_boundary(message) or (
        message["type"] == "assistant" and message.get("finish") not in {None, "tool-calls"}
    )


def same_audience(first, second):
    return (
        first["session"] == second["session"]
        and first["route"] == second["route"]
        and sender(json.loads(first["message"])) == sender(json.loads(second["message"]))
    )


class Bridge:
    def __init__(self, telegram, opencode, directory, workspace):
        self.telegram, self.openc, self.directory = telegram, opencode, directory
        self.workspace = Path(workspace).resolve()
        self.session = os.environ.get("CANDY_SESSION_ID", "ses_candy")
        self.users, self.groups = ids("TELEGRAM_ALLOWED_USER_IDS"), ids("TELEGRAM_ALLOWED_CHAT_IDS")
        self.owner = int(os.environ.get("TELEGRAM_OWNER_ID", "0")) or None
        self.groups_enabled = os.environ.get("TELEGRAM_ENABLE_GROUPS", "1" if self.groups else "0") == "1"
        self.cutoff = int(os.environ.get("TELEGRAM_IGNORE_BEFORE", "0"))
        if not self.users or self.owner and self.owner not in self.users:
            raise ValueError("Configure Telegram users and, if used, an allowed owner ID")
        if not re.fullmatch(r"ses_[A-Za-z0-9_]+", self.session):
            raise ValueError("Invalid Candy session ID")

    def address(self, message):
        chat, topic = message["chat"], thread(message)
        route = f"{chat['id']}:{topic or 0}"
        identity = f"{self.bot['id']}_{chat['id']}_{message['message_id']}"
        return route, f"msg_tg_{identity}"

    def in_workspace(self, session):
        directory = (session.get("location") or {}).get("directory")
        return directory is not None and Path(directory).resolve() == self.workspace

    def accept(self, message):
        return accepted(message, self.bot, self.users, self.groups_enabled, self.groups, self.cutoff)

    async def start(self):
        info = await self.openc.call("/session", "POST", {"location": {"directory": str(self.workspace)}})
        if info["data"]["id"] != self.session:
            raise ValueError("Unexpected Candy session; check the service and CANDY_SESSION_ID")
        self.bot = await self.telegram.call("getMe")
        self.store = Store(self.directory / f"{self.bot['id']}.sqlite3")
        self.forms = Forms(self.store, self.telegram, self.openc)
        logging.info("Telegram @%s ready (Python)", self.bot["username"])
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(self.poll())
            tasks.create_task(self.dispatch())
            tasks.create_task(self.serve_reports())

    async def poll(self):
        offset = None
        while True:
            try:
                body = {"timeout": 25, "limit": 50, "allowed_updates": ["message", "callback_query"]}
                if offset is not None:
                    body["offset"] = offset
                updates = await self.telegram.call("getUpdates", **body)
                if not updates:
                    offset = None
                for update in updates:
                    await self.handle_update(update)
                    offset = update["update_id"] + 1
            except (APIError, OSError) as exc:
                logging.warning("Polling: %s", exc if isinstance(exc, APIError) else type(exc).__name__)
                await asyncio.sleep(getattr(exc, "retry_after", 0) or 3)

    async def handle_update(self, update):
        message = update.get("message")
        callback = update.get("callback_query")
        source = callback or message
        if not source or sender(source) not in self.users:
            return
        target = callback.get("message", {}) if callback else message
        chat = target.get("chat", {})
        if chat.get("type") == "private":
            if chat["id"] != sender(source):
                return
        elif (chat.get("type") not in {"group", "supergroup"} or not self.groups_enabled
              or self.groups and chat["id"] not in self.groups):
            return
        if message and message.get("date", 0) < self.cutoff:
            return
        if message and self.accept(message) and addressed(message, self.bot, include_replies=False):
            await self.accept_message(message)
        elif not await self.forms.handle(update) and message and self.accept(message):
            await self.accept_message(message)

    async def accept_message(self, message):
        if sender(message) not in self.users:
            return
        route, prompt = self.address(message)
        # Telegram may redeliver the last update after a service restart.
        if self.store.job(prompt) or self.store.job(prompt.replace("msg_tg_", "msg_tg_iso_", 1)):
            return
        chat = message["chat"]
        title = chat.get("title") or "Личка с ботом"
        if topic := thread(message):
            title += f" · тема {topic}"
        self.store.observe(route, title[:150], chat["id"], thread(message), sender(message))
        self.store.enqueue(prompt, route, self.session, message)

    async def dispatch(self):
        running = {}
        async with asyncio.TaskGroup() as tasks:
            while True:
                running = {session: task for session, task in running.items() if not task.done()}
                for job in self.store.session_heads():
                    if job["session"] not in running:
                        running[job["session"]] = tasks.create_task(self.dispatch_job(job))
                await asyncio.sleep(0.5)

    async def dispatch_job(self, job):
        try:
            message = json.loads(job["message"])
            if (not self.accept(message) or (job["session"] != self.session)
                    or (message["chat"]["type"] == "private" and sender(message) != message["chat"]["id"])):
                self.store.update(job["prompt"], completed=True)
                return
            if not job["submitted"]:
                if (query := sound_query(message, self.bot["username"])) is not None:
                    await self.send_meme(reply_target(message), query)
                    self.store.update(job["prompt"], completed=True)
                    return
                await self.submit(job)
            await self.forward(job)
        except (APIError, OSError, ValueError) as exc:
            logging.warning("Telegram request: %s", exc if isinstance(exc, APIError) else type(exc).__name__)
            await asyncio.sleep(getattr(exc, "retry_after", 0) or 3)

    async def send_meme(self, target, query):
        try:
            audio = await find_sound(query)
        except (APIError, ValueError):
            await self.send(target, "Каталог мемных звуков сейчас недоступен.")
            return
        if audio is None:
            await self.send(target, "Не нашла такой звук. Попробуй написать точную фразу из мема.")
            return
        try:
            await self.telegram.send_voice(target, audio, mp3=True)
        except APIError as exc:
            if exc.status not in {400, 403, 413}:
                raise
            await self.send(target, "Нашла звук, но Telegram не принял аудио.")

    async def submit(self, job, *, steers=None):
        message = json.loads(job["message"])
        if sender(message) not in self.users:
            self.store.update(job["prompt"], completed=True)
            return
        text, files = await prepare(self.telegram, message, self.bot,
                                    self.directory / "media" / job["prompt"])
        if voice_requested(message):
            text = ("[Пользователь просит голосовой ответ. Напиши короткий текст для озвучивания; "
                    "бот сам превратит финальный ответ в голосовое сообщение.]\n\n" + text)
        author, chat = message["from"], message["chat"]
        origin = {
            "route": job["route"], "chatKind": chat["type"],
            "chatTitle": chat.get("title"), "topic": thread(message),
            "senderID": author["id"], "username": author.get("username"),
            "displayName": " ".join(filter(None, (author.get("first_name"), author.get("last_name")))),
            "isOwner": author["id"] == self.owner,
        }
        body = {"id": job["prompt"], "text": text, "files": files, "delivery": "steer" if steers else "queue",
                 "metadata": {"candyTelegramRoute": job["route"], "senderID": author["id"],
                              "candyTelegramOrigin": origin}}
        if steers:
            body["metadata"]["candyTelegramSteers"] = steers
        path = f"/session/{job['session']}/prompt"
        try:
            response = await self.openc.call(path, "POST", body)
        except APIError as exc:
            if not files or exc.status not in {400, 413, 422}:
                raise
            body["files"] = []
            body["text"] += "\n\n[OpenCode не принял вложение.]"
            response = await self.openc.call(path, "POST", body)
        if response["data"]["id"] != job["prompt"]:
            raise ValueError("Unexpected OpenCode message ID")
        self.store.update(job["prompt"], submitted=True)

    async def turn(self, job):
        path, prompt = f"/session/{job['session']}/message", job["prompt"]
        message_path = f"{path}/{prompt}"
        try:
            await self.openc.call(message_path)
        except APIError as exc:
            if exc.status != 404:
                raise
            try:
                inbox = (await self.openc.call(f"/session/{job['session']}/inbox"))["data"]
            except APIError as inbox_error:
                if inbox_error.status != 404:
                    raise
                raise PromptUnavailable from None
            if any(item["id"] == prompt for item in inbox):
                return [], set(), None
            # The prompt may have entered the message history between the two reads.
            try:
                await self.openc.call(message_path)
            except APIError as message_error:
                if message_error.status != 404:
                    raise
                raise PromptUnavailable from None
        messages, cursor, index = [], None, None
        while True:
            selector = {"cursor": cursor} if cursor else {"order": "desc"}
            page = await self.openc.call(path + "?" + urlencode({"limit": 50, **selector}))
            for message in page["data"]:
                if message["id"] == prompt:
                    index = len(messages)
                messages.append(message)
            next_cursor = page["cursor"].get("next")
            if index is not None and (not next_cursor or any(map(boundary_for_input, messages[index + 1:]))):
                return find_turn(messages, index)
            if not next_cursor or next_cursor == cursor:
                return [], set(), None
            cursor = next_cursor

    async def forward(self, job):
        message, prompt = json.loads(job["message"]), job["prompt"]
        while True:
            try:
                removed = False
                try:
                    texts, assistant_ids, end = await self.turn(job)
                except PromptUnavailable:
                    texts, assistant_ids, end = [], set(), TurnEnd.CLOSED
                    removed = True
                wants_voice = voice_requested(message)
                if self.store.report(prompt) is None and (not wants_voice or end is not None):
                    parts = [part for text in texts for part in split_text(text)]
                    acknowledged = self.store.job(prompt)["sent"]
                    if wants_voice and end == TurnEnd.SUCCESS and parts and not acknowledged:
                        try:
                            audio = await synthesize(texts[-1])
                            if self.store.report(prompt) is None:
                                await self.telegram.send_voice(reply_target(message), audio)
                                acknowledged = len(parts)
                                self.store.update(prompt, sent=acknowledged)
                        except (OSError, ValueError, TimeoutError) as exc:
                            logging.warning("Voice synthesis: %s", type(exc).__name__)
                        except APIError as exc:
                            if exc.status not in {400, 413}:
                                raise
                    for sent, part in enumerate(parts[acknowledged:], acknowledged + 1):
                        if self.store.report(prompt):
                            break
                        await self.send(reply_target(message), part)
                        self.store.update(prompt, sent=sent)
                record = self.store.job(prompt)
                following = self.store.following_job(job)
                if end is not None:
                    if record["form"]:
                        await self.forms.close(prompt, message, json.loads(record["form"]))
                    report = self.store.report(prompt)
                    if report and report["status"] == "voice":
                        self.store.update(prompt, completed=True)
                        return
                    if report:
                        text = ORIGIN_RECEIPT if report["status"] == "sent" else "Доставка отчёта в другой чат не подтверждена; повторно не отправляю."
                        await self.send(reply_target(message), text)
                    elif removed:
                        await self.send(reply_target(message), PROMPT_REMOVED)
                    elif not record["sent"] and not (
                        following and following["submitted"] and same_audience(job, following)
                    ):
                        if end != TurnEnd.SUCCESS:
                            await self.send(reply_target(message), NO_ANSWER)
                    self.store.update(prompt, completed=True)
                    return
                if assistant_ids:
                    await self.forms.sync(job, message, assistant_ids)
                    if (following and not following["submitted"] and same_audience(job, following)
                            and not self.store.job(prompt)["form"] and not self.store.report(prompt)):
                        await self.submit(following, steers=prompt)
            except APIError as exc:
                logging.warning("Forward turn: %s", exc)
            await asyncio.sleep(1.5)

    async def send(self, target, text):
        while True:
            try:
                await self.telegram.send(target, text)
                return
            except APIError as exc:
                if exc.status in {400, 403, 404}:
                    logging.warning("Reply rejected: %s", exc)
                    return
                await asyncio.sleep(exc.retry_after or 3)

    async def serve_reports(self):
        path = self.directory / "report.sock"
        if path.exists():
            if not stat.S_ISSOCK(path.lstat().st_mode):
                raise ValueError("Invalid report socket")
            path.unlink()
        server = await asyncio.start_unix_server(self.report_request, path=str(path), limit=160000)
        path.chmod(0o600)
        try:
            async with server:
                await server.serve_forever()
        finally:
            path.unlink(missing_ok=True)

    async def report_request(self, reader, writer):
        try:
            command = json.loads(await asyncio.wait_for(reader.readline(), 10))
            if command.get("action") == "list":
                author, origin = await self.report_origin(command["session"], command["prompt"])
                result = {"destinations": self.report_destinations(author, origin)}
            elif command.get("action") == "publish":
                result = await self.publish(command)
            elif command.get("action") == "voice":
                result = await self.send_spoken_reply(command)
            else:
                raise ValueError("Неизвестная операция.")
        except (ValueError, KeyError, TypeError, APIError, TimeoutError, OSError) as exc:
            result = {"error": str(exc) if isinstance(exc, (ValueError, APIError)) else "Не удалось подготовить отчёт."}
        try:
            writer.write(json.dumps(result, ensure_ascii=False).encode() + b"\n")
            await writer.drain()
        finally:
            writer.close()

    async def send_spoken_reply(self, command):
        session, prompt = command["session"], command["prompt"]
        await self.report_origin(session, prompt)
        job = self.store.job(prompt)
        if not job or job["completed"] or self.store.report(prompt):
            raise ValueError("Voice replies require an active Telegram request.")
        message = json.loads(job["message"])
        if not voice_requested(message):
            raise ValueError("Voice was not requested by the sender.")
        audio = await synthesize(command["text"])
        if not self.store.reserve_report(prompt, session, job["route"]):
            raise ValueError("Reply already reserved.")
        try:
            await self.telegram.send_voice(reply_target(message), audio)
        except (APIError, OSError):
            self.store.report_status(prompt, "unknown")
            return {"status": "unknown"}
        self.store.report_status(prompt, "voice")
        return {"status": "voice"}

    async def report_origin(self, session, prompt):
        if self.session != session:
            raise ValueError("Wrong conversation.")
        if not re.fullmatch(r"ses_[A-Za-z0-9_]+", session) or not re.fullmatch(r"msg_[A-Za-z0-9_-]+", prompt):
            raise ValueError("Не удалось определить исходный запрос.")
        origin = self.store.job(prompt)
        if origin is not None:
            message = json.loads(origin["message"])
            author = sender(message)
            if origin["session"] != session or author not in self.users:
                raise ValueError("Эта сессия не принадлежит исходному запросу.")
            return author, origin["route"]
        if prompt.startswith("msg_tg_") or self.owner is None:
            raise ValueError("Исходный Telegram-запрос не зарегистрирован.")
        anchor = (await self.openc.call(f"/session/{session}"))["data"]
        if not self.in_workspace(anchor):
            raise ValueError("Сессия не относится к Candy AI.")
        source = (await self.openc.call(f"/session/{session}/message/{prompt}"))["data"]
        if source.get("type") != "user" or (source.get("metadata") or {}).get("candyTelegramRoute"):
            raise ValueError("Не удалось определить исходный запрос.")
        return self.owner, None

    def report_destinations(self, author, origin):
        return [
            item for item in self.store.destinations(author)
            if item["route"] != origin and (
                item["chat"] == author or item["chat"] < 0 and self.groups_enabled
                and (not self.groups or item["chat"] in self.groups)
            )
        ]

    async def publish(self, command):
        session, prompt, route, text = (command[key] for key in ("session", "prompt", "route", "report"))
        if not text.strip() or len(text) > 32000:
            raise ValueError("Некорректный отчёт.")
        author, origin = await self.report_origin(session, prompt)
        destination = next((item for item in self.report_destinations(author, origin) if item["route"] == route), None)
        if destination is None:
            raise ValueError("Этот чат недоступен автору или совпадает с исходным.")
        if not re.fullmatch(r"frm_[A-Za-z0-9_]+", command.get("form", "")):
            raise ValueError("Нужно подтверждение публикации в исходном канале.")
        form = (await self.openc.call(f"/session/{session}/form/{command['form']}"))["data"]
        details = (form.get("metadata") or {}).get("telegramReport")
        status = form.get("state", {})
        fingerprint = hashlib.sha256(text.encode()).hexdigest()
        if (details != {"prompt": prompt, "route": route, "sha256": fingerprint}
                or status.get("status") != "answered" or status.get("answer", {}).get("confirm") != "send"):
            raise ValueError("Этот текст и получатель не подтверждены.")
        if not self.store.reserve_report(prompt, session, route):
            previous = self.store.report(prompt)
            return {"status": previous["status"], "route": previous["route"]}
        target = {"chat_id": destination["chat"]}
        if destination["topic"] is not None:
            target["message_thread_id"] = destination["topic"]
        try:
            for part in split_text(text):
                await self.telegram.send(target, part)
        except APIError as exc:
            self.store.report_status(prompt, "unknown")
            logging.warning("Cross-chat report: %s", exc)
            return {"status": "unknown", "route": route}
        self.store.report_status(prompt, "sent")
        return {"status": "sent", "route": route}


def main():
    os.umask(0o077)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    directory = Path(os.environ.get("CANDY_TELEGRAM_STATE_DIR", state / "candy-telegram"))
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    telegram = Telegram(load_token(os.environ))
    opencode = OpenCode(Path(os.environ.get("OPENCODE_SERVICE_FILE", state / "opencode/service-candy.json")))
    workspace = os.environ.get("CANDY_OPENCODE_WORKSPACE", os.getcwd())
    bridge = Bridge(telegram, opencode, directory, workspace)
    with (directory / "python-bridge.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with contextlib.suppress(KeyboardInterrupt):
            asyncio.run(bridge.start())


if __name__ == "__main__":
    main()
