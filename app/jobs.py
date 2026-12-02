"""Background jobs, backed by the attempts table (no Redis needed).

Two jobs:
  generating_questions -> Claude call 1 -> in_progress (or file_rejected / generation_failed)
  processing           -> transcribe 8 answers -> Claude call 2 -> feedback_ready (or failed)

Run inline (a thread in the web process, default) or as `python worker.py`.
"""
import logging
import threading
import time
from datetime import timedelta

from sqlalchemy import or_, update

from . import emails, storage
from .ai import AIError, generate_feedback, generate_questions
from .models import (FAILED, FILE_REJECTED, GEN_FAILED, GENERATING, IN_PROGRESS, PROCESSING, READY, Attempt,
                     Feedback, Question, db, log_event, now)
from .pdfcheck import MESSAGES
from .transcribe import UNAVAILABLE, transcribe

log = logging.getLogger("worker")
STALE = timedelta(minutes=10)
MAX_TRIES = 3


def _claim(status):
    """Atomically claim one attempt in `status`. Safe with several worker processes."""
    cutoff = now() - STALE
    cand = (Attempt.query.filter(Attempt.status == status)
            .filter(or_(Attempt.job_claimed_at.is_(None), Attempt.job_claimed_at < cutoff))
            .order_by(Attempt.updated_at).first())
    if not cand:
        return None
    res = db.session.execute(
        update(Attempt).where(Attempt.id == cand.id, Attempt.status == status,
                              or_(Attempt.job_claimed_at.is_(None), Attempt.job_claimed_at < cutoff))
        .values(job_claimed_at=now(), job_tries=Attempt.job_tries + 1))
    db.session.commit()
    if res.rowcount != 1:
        return None
    db.session.refresh(cand)
    return cand


def run_questions(attempt):
    d = attempt.defence
    t0 = time.time()
    try:
        data = generate_questions(attempt, d, d.file.extracted_text)
    except AIError as e:
        attempt.status = GEN_FAILED
        attempt.error = str(e)[:2000]
        attempt.job_claimed_at = None
        log_event(d.user, "generation_failed", attempt_id=attempt.id)
        db.session.commit()
        log.warning("question generation failed for %s: %s", attempt.id, e)
        return
    if data.get("not_finance") or data.get("not_english"):
        reason = "not_finance" if data.get("not_finance") else "not_english"
        attempt.status = FILE_REJECTED
        attempt.error = reason
        d.file.status, d.file.reject_reason = "rejected", reason
        log_event(d.user, "file_rejected", reason=reason)
        db.session.commit()
        return
    for q in data["questions"][:8]:
        db.session.add(Question(attempt_id=attempt.id, n=int(q.get("n") or 0) or len(attempt.questions) + 1,
                                text=str(q["text"]).strip(), ref=str(q.get("ref", ""))[:60],
                                angle=str(q.get("angle", ""))[:60]))
    attempt.status = IN_PROGRESS
    attempt.started_at = now()
    attempt.job_claimed_at = None
    log_event(d.user, "questions_generated", seconds=round(time.time() - t0, 1), work_type=d.work_type)
    db.session.commit()


def run_feedback(attempt):
    d = attempt.defence
    try:
        for q in attempt.questions:
            a = q.answer
            if not a or not a.storage_key:
                continue
            if a.transcript_status == "done" and a.transcript:
                continue
            try:
                audio = storage.get(a.storage_key)
                a.transcript = transcribe(attempt.id, audio, a.mime, a.duration_seconds)
            except Exception as e:
                log.warning("could not load recording %s: %s", a.storage_key, e)
                a.transcript = UNAVAILABLE
            a.transcript_status = "unavailable" if a.transcript == UNAVAILABLE else "done"
            db.session.commit()
        result = generate_feedback(attempt, d, d.file.extracted_text)
        fb = result["feedback"]
        attempt.summary = result.get("summary")
        by_n = {int(x.get("n", 0)): x for x in fb}
        for i, q in enumerate(attempt.questions):
            x = by_n.get(q.n) or (fb[i] if i < len(fb) else {})
            if q.feedback:
                db.session.delete(q.feedback)
                db.session.flush()
            db.session.add(Feedback(question_id=q.id, worked=str(x.get("worked", "")),
                                    fix=str(x.get("fix", "")), rehearse=str(x.get("rehearse", "")),
                                    example=str(x.get("example", "")) or None))
        attempt.status = READY
        attempt.feedback_ready_at = now()
        attempt.job_claimed_at = None
        mins = round((attempt.feedback_ready_at - (attempt.finished_at or now())).total_seconds() / 60, 1)
        log_event(d.user, "feedback_ready", minutes_after_finish=mins)
        db.session.commit()
        try:
            from flask import current_app
            link = f"{current_app.config['BASE_URL']}/product/defend/{attempt.id}/feedback"
            emails.feedback_ready_email(d.user, d.title, link)
        except Exception:
            pass
    except Exception as e:
        db.session.rollback()
        attempt = db.session.get(Attempt, attempt.id)
        attempt.error = str(e)[:2000]
        attempt.job_claimed_at = None
        if attempt.job_tries >= MAX_TRIES:
            attempt.status = FAILED
            emails.admin_alert("Feedback failed", f"Attempt {attempt.id} failed after {attempt.job_tries} tries: {e}")
        db.session.commit()
        log.exception("feedback job failed for %s", attempt.id)


def work_once():
    """Process at most one job. Returns True if it did something."""
    a = _claim(GENERATING)
    if a:
        run_questions(a)
        return True
    a = _claim(PROCESSING)
    if a:
        run_feedback(a)
        return True
    return False


def loop(app, idle_sleep=2.0):
    with app.app_context():
        while True:
            try:
                did = work_once()
            except Exception:
                log.exception("worker loop error")
                db.session.rollback()
                did = False
            finally:
                db.session.remove()
            if not did:
                time.sleep(idle_sleep)


_started = False


def start_inline_worker(app):
    global _started
    if _started:
        return
    _started = True
    t = threading.Thread(target=loop, args=(app,), daemon=True, name="defendme-worker")
    t.start()


__all__ = ["work_once", "loop", "start_inline_worker", "MESSAGES"]
