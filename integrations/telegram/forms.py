"""Telegram inline controls for OpenCode question forms."""

import json
import logging
import re

from messages import QUESTION_PREFIX, reply_target, sender
from transport import APIError, split_text


def markup(field, answers):
    marked = answers.get(field["key"], [])
    rows = []
    for index, option in enumerate(field.get("options", [])):
        label = ("✓ " if option["value"] in marked else "") + option["label"][:48]
        rows.append([{"text": label, "callback_data": f"oc:{index}"}])
    if field["type"] == "multiselect":
        rows.append([{"text": "Готово", "callback_data": "oc:done"}])
    if field.get("custom"):
        rows.append([{"text": "Свой ответ", "callback_data": "oc:custom"}])
    rows.append([{"text": "Отменить", "callback_data": "oc:cancel"}])
    return rows


def card_text(state, field):
    prefix = f"{QUESTION_PREFIX} {state['position'] + 1}/{len(state['fields'])}" if len(state["fields"]) > 1 else QUESTION_PREFIX
    text = f"{prefix}: {field.get('title', 'Вопрос')}"
    if field.get("description"):
        text += "\n\n" + field["description"]
    for option in field.get("options", []):
        if option.get("description"):
            text += f"\n\n{option['label']} — {option['description']}"
    if field["type"] == "multiselect":
        text += "\n\nВыбери варианты и нажми «Готово»."
    if field.get("custom"):
        text += "\nСвой вариант можно написать реплаем на этот вопрос."
    return text


class Forms:
    def __init__(self, store, telegram, opencode):
        self.store, self.telegram, self.opencode = store, telegram, opencode

    async def quiet(self, method, **body):
        try:
            await self.telegram.call(method, **body)
        except APIError as exc:
            logging.debug("%s: %s", method, exc)

    async def close(self, prompt, message, state):
        self.store.update(prompt, form=None)
        if state and state.get("card"):
            await self.quiet("editMessageReplyMarkup", chat_id=message["chat"]["id"],
                             message_id=state["card"], reply_markup={"inline_keyboard": []})

    async def sync(self, job, message, assistant_ids):
        prompt = job["prompt"]
        path = f"/session/{job['session']}/form"
        forms = (await self.opencode.call(path))["data"]
        state = self.store.job(prompt)["form"]
        state = json.loads(state) if state else None
        if state is not None:
            if not any(form["id"] == state["id"] for form in forms):
                await self.close(prompt, message, state)
                return
        else:
            form = next((form for form in forms if (form.get("metadata") or {}).get("kind") == "question"
                         and ((form.get("metadata") or {}).get("tool") or {}).get("messageID") in assistant_ids
                         and re.fullmatch(r"frm_[A-Za-z0-9_]+", form["id"])
                         and form["fields"] and all(field["type"] in {"string", "multiselect"}
                                                    for field in form["fields"])), None)
            if form is None:
                return
            state = {"id": form["id"], "fields": form["fields"], "position": 0, "answers": {}}
        path += f"/{state['id']}"
        if state.get("cancel") or state["position"] >= len(state["fields"]):
            try:
                if state.get("cancel"):
                    await self.opencode.call(path, "DELETE")
                else:
                    await self.opencode.call(path + "/reply", "POST", {"answer": state["answers"]})
            except APIError as exc:
                if exc.status == 400:
                    await self.close(prompt, message, state)
                    await self.telegram.send(reply_target(message), "OpenCode не принял ответ. Выбери ещё раз.")
                    return
                if exc.status not in {404, 409}:
                    raise
            await self.close(prompt, message, state)
            return
        if not state.get("card"):
            field = state["fields"][state["position"]]
            target = reply_target(message)
            parts = list(split_text(card_text(state, field)))
            for index in range(state.get("preview_sent", 0), len(parts) - 1):
                await self.telegram.send(target, parts[index], rich=False)
                state["preview_sent"] = index + 1
                self.store.update(prompt, form=state)
            sent = await self.telegram.send(target, parts[-1], rich=False, keyboard=markup(field, state["answers"]))
            state["card"] = sent["message_id"]
            self.store.update(prompt, form=state)

    async def handle(self, update):
        callback = update.get("callback_query")
        message = update.get("message", {})
        target = callback.get("message", {}) if callback else message.get("reply_to_message", {})
        chat = (target.get("chat", {}).get("id") if callback else message.get("chat", {}).get("id"))
        match = self.store.question(chat, target.get("message_id")) if target.get("message_id") else None
        if match is None:
            if callback:
                await self.quiet("answerCallbackQuery", callback_query_id=callback["id"], text="Вопрос уже закрыт.")
            return bool(callback)
        job, original, state = match
        user = sender(callback if callback else message)
        if not user or user != sender(original):
            if callback:
                await self.quiet("answerCallbackQuery", callback_query_id=callback["id"],
                                 text="Ответить может только автор запроса.")
            return True
        if state.get("last_update") == update["update_id"]:
            return True
        field = state["fields"][state["position"]]
        choice = callback.get("data") if callback else None
        answer = None
        if choice == "oc:custom" and field.get("custom"):
            await self.quiet("answerCallbackQuery", callback_query_id=callback["id"],
                             text="Напиши свой вариант реплаем на сообщение с вопросом.")
            return True
        if callback and (selected := re.fullmatch(r"oc:(\d{1,3})", choice or "")):
            index = int(selected[1])
            options = field.get("options", [])
            if index < len(options):
                answer = options[index]["value"]
        elif not callback and field.get("custom"):
            answer = message.get("text", "").strip() or None

        multiple = field["type"] == "multiselect"
        advance = False
        if choice == "oc:cancel":
            state["cancel"] = advance = True
        elif choice == "oc:done" and multiple:
            state["answers"].setdefault(field["key"], [])
            advance = True
        elif answer is not None:
            if multiple:
                values = state["answers"].setdefault(field["key"], [])
                if answer in values and callback:
                    values.remove(answer)
                elif answer not in values:
                    values.append(answer)
            else:
                state["answers"][field["key"]] = answer
                advance = True
        else:
            if callback:
                await self.quiet("answerCallbackQuery", callback_query_id=callback["id"],
                                 text="Вариант недоступен.")
            return True
        card = state["card"]
        if advance:
            state["position"] += 1
            state["card"] = None
            state.pop("preview_sent", None)
        state["last_update"] = update["update_id"]
        self.store.update(job["prompt"], form=state)
        if callback:
            await self.quiet("answerCallbackQuery", callback_query_id=callback["id"],
                             text="Принято." if advance else "Выбор обновлён.")
        await self.quiet("editMessageReplyMarkup", chat_id=chat, message_id=card,
                         reply_markup={"inline_keyboard": [] if advance else markup(field, state["answers"])})
        return True
