"""Claude calls (PRD section 8): questions once per attempt, feedback once per attempt."""
import json
import logging
import os
import re
import time

from flask import current_app

from .config import WORK_TYPE_BY_ID
from .models import AICall, db

log = logging.getLogger(__name__)
PROMPT_DIR = os.path.join(os.path.dirname(__file__), "..", "prompts")


class AIError(Exception):
    pass


def _prompt(name, persona):
    v = current_app.config["PROMPT_VERSION"]
    with open(os.path.join(PROMPT_DIR, f"{name}_{v}.txt"), encoding="utf-8") as f:
        return f.read().format(persona=persona)


def _esc(s):
    # Stop uploaded text from closing our wrapper tags.
    return (s or "").replace("</file>", "</ file>").replace("</answer>", "</ answer>")


def _parse_json(text):
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < 0:
        raise ValueError("no JSON object")
    return json.loads(text[start:end + 1])


def _call(attempt_id, kind, system, user, temperature, max_tokens, timeout):
    import anthropic

    cfg = current_app.config
    client = anthropic.Anthropic(api_key=cfg["ANTHROPIC_API_KEY"], timeout=timeout, max_retries=1)
    t0 = time.time()
    rec = AICall(attempt_id=attempt_id, kind=kind, model=cfg["CLAUDE_MODEL"])
    kwargs = dict(model=cfg["CLAUDE_MODEL"], max_tokens=max_tokens, system=system,
                  messages=[{"role": "user", "content": user}], temperature=temperature)
    try:
        try:
            msg = client.messages.create(**kwargs)
        except anthropic.BadRequestError as e:
            if "temperature" in str(e).lower():  # some models fix sampling; retry without it
                kwargs.pop("temperature")
                msg = client.messages.create(**kwargs)
            else:
                raise
        rec.tokens_in = msg.usage.input_tokens
        rec.tokens_out = msg.usage.output_tokens
        rec.success = True
        return "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
    except Exception as e:
        rec.success = False
        rec.error = str(e)[:300]
        raise AIError(str(e)) from e
    finally:
        rec.latency_ms = int((time.time() - t0) * 1000)
        db.session.add(rec)
        db.session.commit()


def _validate_questions(data):
    if data.get("not_finance") or data.get("not_english"):
        return data
    qs = data.get("questions")
    if not isinstance(qs, list) or len(qs) != 8:
        raise ValueError("need exactly 8 questions")
    for q in qs:
        if not str(q.get("text", "")).strip() or not str(q.get("ref", "")).strip():
            raise ValueError("question missing text or ref")
    return data


def generate_questions(attempt, defence, file_text):
    """Returns {"questions": [...]} or {"not_finance": True} / {"not_english": True}. Raises AIError."""
    if current_app.config["AI_MOCK"]:
        return mock_questions(defence)
    wt = WORK_TYPE_BY_ID.get(defence.work_type, WORK_TYPE_BY_ID["other"])
    system = _prompt("questions", wt["persona"])
    parts = [f"Work type: {wt['label']}"]
    if defence.other_description:
        parts.append(f"Candidate's description: {defence.other_description}")
    if defence.team_sections:
        parts.append(f"Group project. The candidate says they wrote: {defence.team_sections}")
    parts.append(f"<file>\n{_esc(file_text)}\n</file>")
    user = "\n\n".join(parts)
    last = None
    for i in range(2):
        u = user if i == 0 else user + "\n\nReturn valid JSON only, with exactly 8 questions, each with a ref."
        raw = _call(attempt.id, "questions", system, u, 0.4, 2000, 60)
        try:
            return _validate_questions(_parse_json(raw))
        except (ValueError, json.JSONDecodeError) as e:
            last = e
            log.warning("questions JSON invalid (try %s): %s", i + 1, e)
    raise AIError(f"invalid questions JSON: {last}")


SUMMARY_KEYS = ("verdict", "strongest", "priority_fix", "next_step")


def _clean_summary(s):
    """The overall summary is a nice-to-have: if it is missing or malformed, keep the per-question
    feedback and show no summary, rather than failing the whole job."""
    if not isinstance(s, dict) or not str(s.get("verdict", "")).strip():
        return None
    return {k: str(s.get(k, "")).strip() for k in SUMMARY_KEYS}


def generate_feedback(attempt, defence, file_text):
    """Returns {"feedback": [{n, worked, fix, rehearse, example}], "summary": {...} or None}. Raises AIError."""
    questions = attempt.questions
    if current_app.config["AI_MOCK"]:
        return mock_feedback(questions)
    wt = WORK_TYPE_BY_ID.get(defence.work_type, WORK_TYPE_BY_ID["other"])
    system = _prompt("feedback", wt["persona"])
    qa = []
    for q in questions:
        t = (q.answer.transcript if q.answer else "") or ""
        if not t.strip():
            t = "no answer"
        qa.append(f"Question {q.n} ({q.ref}): {q.text}\n<answer n=\"{q.n}\">{_esc(t)}</answer>")
    user = f"<file>\n{_esc(file_text)}\n</file>\n\n" + "\n\n".join(qa)
    last = None
    for i in range(2):
        u = user if i == 0 else user + "\n\nReturn valid JSON only, one entry for each of the 8 questions."
        raw = _call(attempt.id, "feedback", system, u, 0.3, 4000, 120)
        try:
            data = _parse_json(raw)
            fb = data.get("feedback")
            if not isinstance(fb, list) or len(fb) != len(questions):
                raise ValueError("wrong number of feedback entries")
            return {"feedback": fb, "summary": _clean_summary(data.get("summary"))}
        except (ValueError, json.JSONDecodeError, AttributeError) as e:
            last = e
            log.warning("feedback JSON invalid (try %s): %s", i + 1, e)
    raise AIError(f"invalid feedback JSON: {last}")


# ---------- mock mode (no API key): lets the whole flow be clicked through ----------
MOCK_Q = [
    ("Your headline valuation on page 1 sits well above the peer set. Why should this business get a premium?", "Page 1", "why this answer"),
    ("Which single assumption drives your conclusion most, and where on page 4 did you set it?", "Page 4", "key assumption"),
    ("Walk me through how you built the revenue growth figure on page 5.", "Page 5", "how a number was built"),
    ("What would have to be true for your conclusion on page 2 to be wrong?", "Page 2", "what breaks it"),
    ("What is the biggest risk you list on page 7, and how would you see it coming?", "Page 7", "biggest risk"),
    ("If the margin assumption on page 6 fell by one percentage point, what happens to your answer?", "Page 6", "what if"),
    ("If you rewrote this today, what would you change first, and why?", "Page 3", "what you would change"),
    ("How do the comparables on page 8 support or weaken your call?", "Page 8", "market and peers"),
]


def mock_questions(defence):
    return {"questions": [{"n": i + 1, "text": t, "ref": r, "angle": a} for i, (t, r, a) in enumerate(MOCK_Q)]}


def mock_feedback(questions):
    return {"feedback": _mock_lines(questions), "summary": {
        "verdict": "You answered most questions directly, but you rarely backed a claim with a number from your own file. "
                   "An interviewer would see the right instincts without the evidence.",
        "strongest": "Answering the question asked before adding context.",
        "priority_fix": "Anchor every answer in one specific figure from the file, said in the first sentence.",
        "next_step": "Pick your three key numbers and practise saying each in one sentence, out loud."}}


def _mock_lines(questions):
    out = []
    for q in questions:
        t = (q.answer.transcript if q.answer else "") or ""
        if not t.strip() or t.startswith("["):
            out.append({"n": q.n, "worked": "Nothing to credit yet: no usable answer was transcribed.",
                        "fix": "The answer was empty or could not be transcribed. Re-record it.",
                        "rehearse": "Say your conclusion in one sentence before giving any detail.",
                        "example": "My conclusion is X, and the number that drives it is on page 2."})
        else:
            out.append({"n": q.n, "worked": "You answered the question directly rather than restating the file.",
                        "fix": "You did not anchor the answer in a number from the file. Name the figure.",
                        "rehearse": "Lead with the number, then give the reason in one sentence.",
                        "example": "We value it at 14x EV/EBITDA, a premium to Sainsbury at 9x, because of the margin gap on page 4."})
    return out
