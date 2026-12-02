"""Speech-to-text (OpenAI audio transcription API). Mocked when no key is set."""
import time

import requests
from flask import current_app

from .models import AICall, db

UNAVAILABLE = "[transcription unavailable]"


def transcribe(attempt_id, audio: bytes, mime: str, duration_seconds: int) -> str:
    cfg = current_app.config
    if not cfg["OPENAI_API_KEY"]:
        return ("(Mock transcript: no transcription key is set, so this is placeholder text.) "
                "My view rests on the margin gap versus peers and the growth assumption on page five.")
    ext = "mp4" if "mp4" in (mime or "") else "webm"
    last = None
    for attempt in range(3):  # first try + 2 retries (PRD 9)
        t0 = time.time()
        rec = AICall(attempt_id=attempt_id, kind="transcription", model=cfg["TRANSCRIBE_MODEL"],
                     audio_seconds=duration_seconds or 0)
        try:
            r = requests.post(
                "https://api.openai.com/v1/audio/transcriptions",
                headers={"Authorization": f"Bearer {cfg['OPENAI_API_KEY']}"},
                files={"file": (f"answer.{ext}", audio, mime or "audio/webm")},
                data={"model": cfg["TRANSCRIBE_MODEL"], "language": "en", "response_format": "json"},
                timeout=180)
            r.raise_for_status()
            rec.success = True
            return (r.json().get("text") or "").strip()
        except Exception as e:
            rec.success = False
            rec.error = str(e)[:300]
            last = e
            time.sleep(2 * (attempt + 1))
        finally:
            rec.latency_ms = int((time.time() - t0) * 1000)
            db.session.add(rec)
            db.session.commit()
    current_app.logger.warning("transcription failed: %s", last)
    return UNAVAILABLE
