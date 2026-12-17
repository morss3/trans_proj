import os
from functools import lru_cache
from io import BytesIO
from threading import Lock

import av
import numpy as np

lock = Lock()


class InvalidAudio(ValueError):
    pass


@lru_cache(maxsize=1)
def model():
    from faster_whisper import WhisperModel
    return WhisperModel(os.getenv("WHISPER_MODEL", "small"), device="cpu", compute_type="int8", cpu_threads=1)


def transcribe_audio(audio_bytes: bytes, language: str = "ru") -> str:
    with lock:
        try:
            with av.open(BytesIO(audio_bytes)) as stream:
                if not stream.streams.audio:
                    raise ValueError
                samples = []
                resampler = av.AudioResampler(format="flt", layout="mono", rate=16000)
                duration = 0
                for frame in stream.decode(audio=0):
                    duration += frame.samples / frame.sample_rate
                    if duration > 61:
                        raise ValueError
                    samples.extend(output.to_ndarray().ravel() for output in resampler.resample(frame))
                samples.extend(output.to_ndarray().ravel() for output in resampler.resample(None))
                if not samples:
                    raise ValueError
        except (av.FFmpegError, ValueError, ZeroDivisionError) as exc:
            raise InvalidAudio("Проверьте формат и длительность записи (до 60 секунд).") from exc
        segments, _ = model().transcribe(np.concatenate(samples), language=language, vad_filter=True, beam_size=3, temperature=0.0, no_repeat_ngram_size=3)
        text = " ".join(segment.text.strip() for segment in segments).strip()
        if not text:
            raise InvalidAudio("Речь не обнаружена. Попробуйте ещё раз.")
        return text
