"""Prepare Telegram audio and video for the text/image OpenCode session."""

import json
import os
import sys
from pathlib import Path

import av
import numpy as np
from faster_whisper import WhisperModel


SAMPLE_RATE = 16000
MAX_AUDIO_SECONDS = 600
MAX_FRAMES = 6
OPTIONS = {"protocol_whitelist": "pipe"}


def decode_audio(source):
    with source.open("rb") as file, av.open(file, options=OPTIONS) as container:
        if not container.streams.audio:
            return None, False
        resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
        remaining = SAMPLE_RATE * MAX_AUDIO_SECONDS
        samples = []
        for frame in container.decode(audio=0):
            for converted in resampler.resample(frame):
                sample = converted.to_ndarray().reshape(-1)
                samples.append(sample[:remaining])
                remaining -= min(remaining, sample.size)
                if remaining == 0:
                    return np.concatenate(samples).astype(np.float32) / 32768, True
        for converted in resampler.resample(None):
            sample = converted.to_ndarray().reshape(-1)
            samples.append(sample[:remaining])
            remaining -= min(remaining, sample.size)
        if not samples:
            return None, False
        return np.concatenate(samples).astype(np.float32) / 32768, remaining == 0


def extract_frames(source):
    with source.open("rb") as file, av.open(file, options=OPTIONS) as container:
        if not container.streams.video:
            return []
        stream = container.streams.video[0]
        stream.codec_context.thread_count = 2
        start = stream.start_time or 0
        duration = stream.duration
        if not duration and container.duration and stream.time_base:
            duration = int(container.duration / av.time_base / stream.time_base)
        count = MAX_FRAMES if duration and duration > 0 else 1
        frames = []
        for index in range(count):
            offset = int(duration * (index + 0.5) / count) if count > 1 else 0
            if count > 1:
                container.seek(start + offset, stream=stream)
            for frame in container.decode(stream):
                if frame.pts is not None and frame.pts < start + offset:
                    continue
                image = frame.to_image()
                image.thumbnail((960, 960))
                name = f"frame-{index + 1}.jpg"
                image.save(source.parent / name, quality=82)
                frames.append(name)
                break
        return frames


def main():
    source, kind, model_dir = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
    result = {"frames": [], "transcript": "", "warnings": []}
    if kind == "video":
        try:
            result["frames"] = extract_frames(source)
        except (av.FFmpegError, OSError, ValueError):
            pass
        if not result["frames"]:
            result["warnings"].append("Не удалось извлечь кадры видео.")
    try:
        audio, truncated = decode_audio(source)
        if audio is not None and audio.size:
            model = WhisperModel(
                model_dir, device="cpu", compute_type="int8", cpu_threads=4, local_files_only=True
            )
            segments, _ = model.transcribe(audio, vad_filter=True, beam_size=3,
                                           language=os.getenv("CANDY_SPEECH_LANGUAGE") or None)
            result["transcript"] = " ".join(segment.text.strip() for segment in segments).strip()
            if not result["transcript"]:
                result["warnings"].append("Речь на записи не распознана.")
            if truncated:
                result["warnings"].append("Распознаны только первые 10 минут аудио.")
    except (av.FFmpegError, OSError, RuntimeError, ValueError):
        result["warnings"].append("Не удалось распознать аудиодорожку.")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
