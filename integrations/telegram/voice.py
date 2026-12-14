"""Synthesize short Telegram voice replies locally."""

import asyncio
import re


VOICE_REQUEST = re.compile(
    r"(?<!\w)/voice(?:@\w+)?(?=\s|$)"
    r"|\b(?:ответь|скажи|расскажи|объясни|прочитай|отправь|пришли|запиши|сделай)\b"
    r"[^.!?\n]{0,40}\b(?:голосом|голосово[ей]|голосовух(?:у|ой)|головухой|войс(?:ом)?)\b"
    r"|\b(?:голосом|голосовухой|войсом)\s+(?:ответь|скажи|расскажи|объясни|прочитай)\b"
    r"|\bозвучь\b",
    re.IGNORECASE,
)


def voice_requested(message):
    text = message.get("text") or message.get("caption") or ""
    return bool(VOICE_REQUEST.search(text) and not re.search(
        r"\b(?:не (?:ответь|отвечай|записывай|озвучивай|отправляй)|без голосов(?:ых|ух))\b",
        text, re.IGNORECASE,
    ))


async def run_audio(*command, data):
    process = await asyncio.create_subprocess_exec(
        *command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        output, _ = await asyncio.wait_for(process.communicate(data), 20)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    if process.returncode or not output:
        raise ValueError(f"{command[0]} could not produce audio")
    return output


async def synthesize(text):
    if len(text) > 4000:
        raise ValueError("voice reply is too long")
    text = re.sub(r"\[([^\]\n]+)\]\(https?://[^)\n]+\)", r"\1", text)
    text = re.sub(r"[*`#]", "", text)
    language = "ru" if re.search(r"[а-яё]", text, re.IGNORECASE) else "en"
    wav = await run_audio("espeak-ng", "--stdin", "--stdout", "-v", language,
                          "-s", "155", data=text.encode())
    return await run_audio("opusenc", "--quiet", "--bitrate", "24", "-", "-", data=wav)
