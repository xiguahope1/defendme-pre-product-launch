import io
import json
import os
import zipfile
from datetime import date, datetime

from flask import (Blueprint, abort, current_app, flash, jsonify, redirect, render_template, request,
                   send_file, url_for)
from flask_login import current_user, login_required, logout_user

from . import emails, storage
from .config import CASES, FIRM_TYPES, LOCATIONS, ROLES, SOURCES, WORK_TYPE_BY_ID, WORK_TYPES, YEARS
from .models import (FAILED, FILE_REJECTED, GEN_FAILED, GENERATING, IN_PROGRESS, PROCESSING, READY, Acquisition, Answer,
                     Attempt, Defence, File, Question, QuestionRating, Rating, User, db, log_event, now, uid)
from .pdfcheck import MESSAGES, check_and_extract
from .util import owned_or_404, portal_required

bp = Blueprint("portal", __name__)

AUDIO_TYPES = {"video/webm", "video/mp4", "audio/webm", "audio/mp4", "audio/ogg", "video/quicktime",
               "audio/mpeg", "audio/x-m4a", "audio/wav"}
MAX_ANSWER_BYTES = 80 * 1024 * 1024
MAX_ANSWER_SECONDS = 180


def _attempt_or_404(attempt_id):
    a = db.session.get(Attempt, attempt_id)
    if not a:
        abort(404)
    owned_or_404(a.defence, current_user.id)
    return a


def _parse_date(s):
    try:
        return date.fromisoformat(s) if s else None
    except ValueError:
        return None


LINKEDIN_ERROR = "That doesn't look like a LinkedIn profile link. It should look like linkedin.com/in/your-name."


def _linkedin(s):
    """Returns (clean https URL or None, error or None). Only linkedin.com links are kept, so the
    admin page never renders a link to somewhere else."""
    s = (s or "").strip()
    if not s:
        return None, None
    from urllib.parse import urlparse
    u = urlparse(s if "://" in s else "https://" + s)
    host = (u.hostname or "").lower()
    if u.scheme not in ("http", "https") or not (host == "linkedin.com" or host.endswith(".linkedin.com")) \
            or len(u.path.strip("/")) < 3:
        return None, LINKEDIN_ERROR
    return f"https://{host}{u.path.rstrip('/')}"[:300], None


def _delete_defence_storage(d):
    keys = []
    if d.file and d.file.id != d.user.profile.cv_file_id and \
            not Defence.query.filter(Defence.file_id == d.file.id, Defence.id != d.id).first():
        keys.append(d.file.storage_key)
    for a in d.attempts:
        for q in a.questions:
            if q.answer and q.answer.storage_key:
                keys.append(q.answer.storage_key)
    try:
        storage.delete(keys)
    except Exception as e:
        current_app.logger.error("storage delete failed for defence %s: %s", d.id, e)
        emails.admin_alert("Storage delete failed", f"Defence {d.id}: {e}. Keys: {keys}")


# ---------------------------------------------------------------- onboarding
@bp.route("/onboarding", methods=["GET", "POST"])
@login_required
def onboarding():
    p = current_user.profile
    step = int(request.values.get("step", 1))
    step = min(max(step, 1), 3)
    error = None
    if request.method == "POST":
        action = request.form.get("action", "next")
        if step == 1:
            p.full_name = request.form.get("full_name", "").strip()[:200]
            p.university = request.form.get("university", "").strip()[:200]
            yr = request.form.get("year_of_study", "")
            p.year_of_study = yr if yr in YEARS else None
            li, li_err = _linkedin(request.form.get("linkedin_url"))
            if not li_err:
                p.linkedin_url = li
            acq = Acquisition.query.filter_by(user_id=current_user.id).first()
            src = request.form.get("source", "")
            if acq and src in SOURCES:
                acq.source = src
            current_user.contact_ok = bool(request.form.get("contact_ok"))
            if action == "next" and (not p.full_name or not p.university):
                error = "Add your name and university to continue."
            elif action == "next" and li_err:
                error = li_err
        elif step == 2:
            p.roles = [r for r in request.form.getlist("roles") if r in ROLES]
            p.firm_types = [f for f in request.form.getlist("firm_types") if f in FIRM_TYPES]
            loc = request.form.get("location", "")
            p.location = loc if loc in LOCATIONS else None
            if action == "next" and not p.roles:
                error = "Pick at least one role."
        elif step == 3:
            p.interview_date = _parse_date(request.form.get("interview_date"))
            cv = request.files.get("cv")
            if cv and cv.filename:
                error = _save_cv(cv)
        db.session.commit()
        if not error:
            if action == "back":
                return redirect(url_for("portal.onboarding", step=step - 1))
            if step < 3:
                return redirect(url_for("portal.onboarding", step=step + 1))
            current_user.onboarded = True
            log_event(current_user, "onboarding_completed", roles=p.roles, year=p.year_of_study)
            db.session.commit()
            flash("Profile created")
            return redirect(url_for("portal.dashboard"))
    return render_template("portal/onboarding.html", step=step, p=p, error=error, roles=ROLES,
                           firms=FIRM_TYPES, locations=LOCATIONS, years=YEARS, sources=SOURCES,
                           acq=Acquisition.query.filter_by(user_id=current_user.id).first())


def _save_cv(fs):
    data = fs.read()
    res = check_and_extract(data, min_words=100)
    if not res.ok:
        return res.message
    key = f"{current_user.id}/cv/{uid()}.pdf"
    storage.put(key, data, "application/pdf")
    old = db.session.get(File, current_user.profile.cv_file_id) if current_user.profile.cv_file_id else None
    f = File(user_id=current_user.id, storage_key=key, original_name=fs.filename[:255], sha256=res.sha256,
             size_bytes=len(data), pages=res.pages, word_count=res.words, extracted_text=res.text)
    db.session.add(f)
    db.session.flush()
    current_user.profile.cv_file_id = f.id
    if old and not Defence.query.filter_by(file_id=old.id).first():
        storage.delete([old.storage_key])
        db.session.delete(old)
    return None


# ---------------------------------------------------------------- dashboard
@bp.route("/")
@portal_required
def dashboard():
    p = current_user.profile
    days = (p.interview_date - date.today()).days if p.interview_date else None
    defs = current_user.defences
    generating = [d for d in defs if d.latest and d.latest.status == GENERATING]
    attempts = [a for d in defs for a in d.attempts]
    # Up to three of the candidate's own questions for the hero, newest defence first (examples are shown otherwise)
    hero_qs = []
    for d in defs:
        for a in reversed(d.attempts):
            if a.questions:
                label = "From your CV" if d.work_type == "cv" else "From " + (d.title or "your work")
                hero_qs += [(label, q.text) for q in a.questions[:3 - len(hero_qs)]]
                break
        if len(hero_qs) >= 3:
            break
    resume = next((d.latest for d in defs if d.latest and d.latest.status == IN_PROGRESS), None)
    fix = next(((d, d.latest_summary) for d in defs if d.latest_summary and d.latest_summary.get("priority_fix")), None)
    stats = dict(ready=sum(1 for d in defs if d.latest and d.latest.status == READY),
                 active=sum(1 for d in defs if d.latest and d.latest.status in (GENERATING, IN_PROGRESS, PROCESSING)),
                 attempts=len(attempts), defences=len(defs),
                 answered=sum(a.answered_count() for a in attempts))
    return render_template("portal/dashboard.html", p=p, days=days, recent=defs[:5], generating=generating,
                           hero_qs=hero_qs, resume=resume, fix=fix, stats=stats,
                           cv_file=db.session.get(File, p.cv_file_id) if p.cv_file_id else None)


@bp.route("/interview-date", methods=["POST"])
@portal_required
def interview_date():
    current_user.profile.interview_date = _parse_date(request.form.get("interview_date"))
    db.session.commit()
    flash("Interview date saved" if current_user.profile.interview_date else "Date cleared")
    return redirect(url_for("portal.dashboard"))


# ---------------------------------------------------------------- new defence
@bp.route("/defend/new")
@portal_required
def defend_new():
    return render_template("portal/defend_type.html", types=WORK_TYPES)


@bp.route("/defend/new/<work_type>", methods=["GET", "POST"])
@portal_required
def defend_upload(work_type):
    wt = WORK_TYPE_BY_ID.get(work_type) or abort(404)
    prev = None
    if request.args.get("from"):
        prev = db.session.get(Defence, request.args["from"])
        if prev and prev.user_id != current_user.id:
            prev = None
    case = None
    if work_type == "case":  # starter case from the Case library: ?case=<index>, or the case of the defence being redone
        i = request.values.get("case", type=int)
        if i is None and prev:
            i = next((k for k, c in enumerate(CASES) if c["title"] == prev.title), None)
        if i is None or not 0 <= i < len(CASES):
            return redirect(url_for("portal.cases"))
        case = dict(CASES[i], i=i)
    form = {"other_description": prev.other_description if prev else "",
            "team": bool(prev and prev.team_sections), "team_sections": (prev.team_sections if prev else "") or "",
            "consent": bool(prev)}
    error = None
    cv_file = db.session.get(File, current_user.profile.cv_file_id) if current_user.profile.cv_file_id else None
    if request.method == "POST":
        form = {"other_description": request.form.get("other_description", "").strip()[:300],
                "team": bool(request.form.get("team")) and work_type != "cv",
                "team_sections": request.form.get("team_sections", "").strip()[:500],
                "consent": bool(request.form.get("consent"))}
        upload = request.files.get("file")
        use_cv = work_type == "cv" and request.form.get("use_saved_cv") and cv_file
        if not use_cv and (not upload or not upload.filename):
            error = "Choose a PDF to upload first."
        elif work_type == "other" and not form["other_description"]:
            error = "Describe your work in one line first."
        elif form["team"] and not form["team_sections"]:
            error = "Tell us which sections you wrote."
        elif not form["consent"]:
            error = "Tick the box to agree to recording first."
        else:
            if use_cv:
                f = cv_file
                res_ok = True
            else:
                data = upload.read()
                res = check_and_extract(data, min_words=100 if work_type == "cv" else 300)
                res_ok = res.ok
                if not res.ok:
                    error = res.message
                    if res.reason == "pages":
                        error += " "  # template adds the Help link
                    log_event(current_user, "file_rejected", reason=res.reason)
                    db.session.commit()
                    pages_link = res.reason == "pages"
                    return render_template("portal/defend_upload.html", wt=wt, form=form, error=error,
                                           pages_link=pages_link, cv_file=cv_file, case=case), 400
                key = f"{current_user.id}/work/{uid()}.pdf"
                try:
                    storage.put(key, data, "application/pdf")
                except Exception as e:
                    current_app.logger.error("upload to storage failed: %s", e)
                    return render_template("portal/defend_upload.html", wt=wt, form=form, cv_file=cv_file, case=case,
                                           error="Upload failed. Check your connection and try again."), 502
                f = File(user_id=current_user.id, storage_key=key, original_name=upload.filename[:255],
                         sha256=res.sha256, size_bytes=len(data), pages=res.pages, word_count=res.words,
                         extracted_text=res.text)
                db.session.add(f)
                db.session.flush()
            if res_ok:
                title = "My CV" if work_type == "cv" else os.path.splitext(f.original_name or "My work")[0] \
                    .replace("_", " ").replace("-", " ").strip()[:200] or wt["label"]
                if case:
                    title = case["title"]
                    form["other_description"] = f"Starter case: {case['title']}"  # tells the interviewer which case
                d = Defence(user_id=current_user.id, file_id=f.id, work_type=work_type,
                            other_description=form["other_description"] if work_type in ("other", "case") else None,
                            team_sections=form["team_sections"] if form["team"] else None,
                            title=title, consent_at=now())
                db.session.add(d)
                db.session.flush()
                a = Attempt(defence_id=d.id, number=1, status=GENERATING,
                            prompt_version=current_app.config["PROMPT_VERSION"],
                            model=current_app.config["CLAUDE_MODEL"])
                db.session.add(a)
                log_event(current_user, "defence_started", work_type=work_type, team=form["team"])
                log_event(current_user, "attempt_started", attempt_number=1)
                db.session.commit()
                return redirect(url_for("portal.session_view", attempt_id=a.id))
    return render_template("portal/defend_upload.html", wt=wt, form=form, error=error, cv_file=cv_file,
                           pages_link=False, case=case)


# ---------------------------------------------------------------- question bank, case library, resources
@bp.route("/questions")
def questions():
    """Question bank from the DefendMe prototype. Runs in the browser (static/qbank.js); open without an
    account, as in the prototype, so the DefendMe page can link to it."""
    return render_template("portal/questions.html")


@bp.route("/cases")
@portal_required
def cases():
    return render_template("portal/cases.html", cases=CASES)


@bp.route("/resources")
@portal_required
def resources():
    return render_template("portal/resources.html")


# ---------------------------------------------------------------- session
@bp.route("/defend/<attempt_id>")
@portal_required
def session_view(attempt_id):
    a = _attempt_or_404(attempt_id)
    d = a.defence
    if a.status == READY:
        return redirect(url_for("portal.feedback", attempt_id=a.id))
    if a.status in (PROCESSING, FAILED):
        return render_template("portal/processing.html", a=a, d=d)
    if a.status in (GENERATING, FILE_REJECTED, GEN_FAILED):
        reject_msg = MESSAGES.get(a.error) if a.status == FILE_REJECTED else None
        return render_template("portal/generating.html", a=a, d=d, reject_msg=reject_msg)
    qs = [{"id": q.id, "n": q.n, "text": q.text, "ref": q.ref,
           "answered": bool(q.answer and q.answer.storage_key),
           "duration": (q.answer.duration_seconds if q.answer else 0) or 0} for q in a.questions]
    start = next((i for i, q in enumerate(qs) if not q["answered"]), len(qs) - 1)
    return render_template("portal/session.html", a=a, d=d, qs=qs, start=start)


@bp.route("/defend/<attempt_id>/status")
@login_required
def status(attempt_id):
    a = _attempt_or_404(attempt_id)
    return jsonify(status=a.status)


@bp.route("/defend/<attempt_id>/retry-questions", methods=["POST"])
@portal_required
def retry_questions(attempt_id):
    a = _attempt_or_404(attempt_id)
    if a.status == GEN_FAILED:
        a.status, a.error, a.job_claimed_at, a.job_tries = GENERATING, None, None, 0
        db.session.commit()
    return redirect(url_for("portal.session_view", attempt_id=a.id))


@bp.route("/answer/<question_id>", methods=["POST"])
@portal_required
def upload_answer(question_id):
    q = db.session.get(Question, question_id) or abort(404)
    a = q.attempt
    owned_or_404(a.defence, current_user.id)
    if a.status != IN_PROGRESS:
        return jsonify(ok=False, error="This defence is no longer accepting answers."), 409
    blob = request.files.get("audio")
    if not blob:
        return jsonify(ok=False, error="No recording received."), 400
    mime = (blob.mimetype or "video/webm").split(";")[0].strip().lower()
    if mime not in AUDIO_TYPES:
        return jsonify(ok=False, error="Unsupported recording format."), 400
    data = blob.read()
    if not data or len(data) > MAX_ANSWER_BYTES:
        return jsonify(ok=False, error="Recording is empty or too large."), 400
    try:
        duration = max(1, min(int(float(request.form.get("duration", 0))), MAX_ANSWER_SECONDS))
    except ValueError:
        duration = 1
    ext = "mp4" if "mp4" in mime or "quicktime" in mime else "webm"
    key = f"{current_user.id}/answers/{a.id}/{q.n}-{uid()[:8]}.{ext}"
    try:
        storage.put(key, data, mime)
    except Exception as e:
        current_app.logger.error("answer upload failed: %s", e)
        return jsonify(ok=False, error="Upload failed. Retrying..."), 502
    ans = q.answer
    old_key = None
    if ans:
        old_key = ans.storage_key
        ans.rerecord_count = (ans.rerecord_count or 0) + (1 if old_key else 0)
        ans.storage_key, ans.mime, ans.duration_seconds = key, mime, duration
        ans.transcript, ans.transcript_status = None, "pending"
    else:
        ans = Answer(question_id=q.id, storage_key=key, mime=mime, duration_seconds=duration)
        db.session.add(ans)
    log_event(current_user, "answer_recorded", question_n=q.n, duration=duration,
              rerecord_count=ans.rerecord_count or 0)
    db.session.commit()
    if old_key:
        try:
            storage.delete([old_key])
        except Exception:
            pass
    return jsonify(ok=True, answered=a.answered_count())


@bp.route("/defend/<attempt_id>/finish", methods=["POST"])
@portal_required
def finish(attempt_id):
    a = _attempt_or_404(attempt_id)
    if a.status != IN_PROGRESS:
        return redirect(url_for("portal.session_view", attempt_id=a.id))
    if a.answered_count() < len(a.questions):
        flash("Record an answer to every question first.")
        return redirect(url_for("portal.session_view", attempt_id=a.id))
    a.status, a.finished_at, a.job_claimed_at, a.job_tries = PROCESSING, now(), None, 0
    mins = round((a.finished_at - (a.started_at or a.created_at)).total_seconds() / 60, 1)
    log_event(current_user, "defence_finished", total_minutes=mins)
    db.session.commit()
    return redirect(url_for("portal.session_view", attempt_id=a.id))


@bp.route("/defend/<attempt_id>/leave", methods=["POST"])
@portal_required
def leave(attempt_id):
    a = _attempt_or_404(attempt_id)
    if a.status == IN_PROGRESS:
        log_event(current_user, "defence_abandoned", last_question_reached=a.answered_count() + 1)
        db.session.commit()
    flash("Your recorded answers are saved. Resume from My defences.")
    return redirect(url_for("portal.defences"))


# ---------------------------------------------------------------- feedback
@bp.route("/defend/<attempt_id>/feedback")
@portal_required
def feedback(attempt_id):
    a = _attempt_or_404(attempt_id)
    if a.status != READY:
        return redirect(url_for("portal.session_view", attempt_id=a.id))
    if not a.feedback_viewed_at and a.defence.user_id == current_user.id:
        a.feedback_viewed_at = now()
        log_event(current_user, "feedback_viewed", attempt_id=a.id)
        db.session.commit()
    return render_template("portal/feedback.html", a=a, d=a.defence)


@bp.route("/answer/<question_id>/media")
@portal_required
def answer_media(question_id):
    q = db.session.get(Question, question_id) or abort(404)
    owned_or_404(q.attempt.defence, current_user.id)
    if not q.answer or not q.answer.storage_key:
        abort(404)
    log_event(current_user, "recording_played", question_n=q.n)
    db.session.commit()
    return redirect(storage.signed_url(q.answer.storage_key))


@bp.route("/files/local/<token>")
@login_required
def local_file(token):
    try:
        key = storage.resolve_local_token(token)
    except Exception:
        abort(404)
    # keys start with the owner's user id
    if not (key.startswith(current_user.id + "/") or current_user.is_admin):
        abort(404)
    data = storage.get(key)
    mime = "application/pdf" if key.endswith(".pdf") else ("video/mp4" if key.endswith(".mp4") else "video/webm")
    return send_file(io.BytesIO(data), mimetype=mime, conditional=True, max_age=0)


@bp.route("/defend/<attempt_id>/rate", methods=["POST"])
@portal_required
def rate(attempt_id):
    a = _attempt_or_404(attempt_id)
    use = request.form.get("usefulness")
    if use not in ("very", "somewhat", "not"):
        flash("Choose how useful it was first.")
        return redirect(url_for("portal.feedback", attempt_id=a.id) + "#rate")
    nps = request.form.get("nps")
    nps = int(nps) if nps and nps.isdigit() and 0 <= int(nps) <= 10 else None
    if not a.rating:
        db.session.add(Rating(attempt_id=a.id, user_id=current_user.id, usefulness=use, nps=nps,
                              comment=request.form.get("comment", "").strip()[:2000] or None))
        log_event(current_user, "rating_submitted", usefulness=use, nps=nps)
        db.session.commit()
    flash("Thanks, your feedback helps us improve DefendMe")
    return redirect(url_for("portal.feedback", attempt_id=a.id) + "#rate")


@bp.route("/question/<question_id>/realistic", methods=["POST"])
@portal_required
def question_realistic(question_id):
    q = db.session.get(Question, question_id) or abort(404)
    owned_or_404(q.attempt.defence, current_user.id)
    v = request.form.get("realistic") == "yes"
    if q.rating:
        q.rating.realistic = v
    else:
        db.session.add(QuestionRating(question_id=q.id, user_id=current_user.id, realistic=v))
    log_event(current_user, "question_rated", angle=q.angle, realistic=v)
    db.session.commit()
    if request.headers.get("X-Requested-With") == "fetch":
        return jsonify(ok=True)
    return redirect(url_for("portal.feedback", attempt_id=q.attempt_id) + f"#q{q.n}")


@bp.route("/defences/<defence_id>/try-again", methods=["POST"])
@portal_required
def try_again(defence_id):
    d = owned_or_404(db.session.get(Defence, defence_id), current_user.id)
    n = (d.attempts[-1].number if d.attempts else 0) + 1
    a = Attempt(defence_id=d.id, number=n, status=GENERATING,
                prompt_version=current_app.config["PROMPT_VERSION"], model=current_app.config["CLAUDE_MODEL"])
    db.session.add(a)
    log_event(current_user, "attempt_started", attempt_number=n)
    db.session.commit()
    return redirect(url_for("portal.session_view", attempt_id=a.id))


# ---------------------------------------------------------------- my defences
@bp.route("/defences")
@portal_required
def defences():
    return render_template("portal/defences.html", defences=current_user.defences)


@bp.route("/defences/<defence_id>/delete", methods=["POST"])
@portal_required
def delete_defence(defence_id):
    d = owned_or_404(db.session.get(Defence, defence_id), current_user.id)
    _delete_defence_storage(d)
    f = d.file
    db.session.delete(d)
    db.session.flush()
    if f and f.id != current_user.profile.cv_file_id and not Defence.query.filter_by(file_id=f.id).first():
        db.session.delete(f)
    log_event(current_user, "defence_deleted")
    db.session.commit()
    flash("Deleted")
    return redirect(request.form.get("back") or url_for("portal.defences"))


# ---------------------------------------------------------------- profile
@bp.route("/profile", methods=["GET", "POST"])
@portal_required
def profile():
    p = current_user.profile
    editing = request.args.get("edit") == "1"
    error = None
    if request.method == "POST":
        name = request.form.get("full_name", "").strip()
        if not name:
            error = "Your name cannot be empty."
            editing = True
        else:
            p.full_name = name[:200]
            p.university = request.form.get("university", "").strip()[:200]
            yr = request.form.get("year_of_study", "")
            p.year_of_study = yr if yr in YEARS else p.year_of_study
            p.roles = [r for r in request.form.getlist("roles") if r in ROLES]
            p.firm_types = [f for f in request.form.getlist("firm_types") if f in FIRM_TYPES]
            loc = request.form.get("location", "")
            p.location = loc if loc in LOCATIONS else p.location
            p.interview_date = _parse_date(request.form.get("interview_date"))
            li, error = _linkedin(request.form.get("linkedin_url"))
            if not error:
                p.linkedin_url = li
            cv = request.files.get("cv")
            if cv and cv.filename:
                error = _save_cv(cv) or error
            db.session.commit()
            if not error:
                flash("Profile saved")
                return redirect(url_for("portal.profile"))
            editing = True
    attempts = sum(len(d.attempts) for d in current_user.defences)
    cv_file = db.session.get(File, p.cv_file_id) if p.cv_file_id else None
    return render_template("portal/profile.html", p=p, editing=editing, error=error, attempts=attempts,
                           cv_file=cv_file, roles=ROLES, firms=FIRM_TYPES, locations=LOCATIONS, years=YEARS)


@bp.route("/profile/cv")
@portal_required
def view_cv():
    f = db.session.get(File, current_user.profile.cv_file_id) if current_user.profile.cv_file_id else None
    owned_or_404(f, current_user.id)
    return redirect(storage.signed_url(f.storage_key))


@bp.route("/profile/export", methods=["POST"])
@portal_required
def export():
    buf = io.BytesIO()
    p = current_user.profile
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("profile.json", json.dumps({
            "email": current_user.email, "full_name": p.full_name, "university": p.university,
            "year_of_study": p.year_of_study, "roles": p.roles, "firm_types": p.firm_types,
            "location": p.location, "interview_date": p.interview_date.isoformat() if p.interview_date else None,
            "joined": current_user.created_at.isoformat()}, indent=2))
        for d in current_user.defences:
            folder = f"defences/{d.created_at:%Y-%m-%d}-{d.id[:8]}"
            if d.file:
                try:
                    z.writestr(f"{folder}/{d.file.original_name or 'work.pdf'}", storage.get(d.file.storage_key))
                except Exception:
                    pass
            for a in d.attempts:
                lines = [f"{d.title} - attempt {a.number}", ""]
                if a.summary:
                    s = a.summary
                    lines += [f"Overall: {s.get('verdict', '')}", f"Keep doing: {s.get('strongest', '')}",
                              f"Fix first: {s.get('priority_fix', '')}", f"Practise next: {s.get('next_step', '')}", ""]
                for q in a.questions:
                    lines += [f"Q{q.n} ({q.ref}): {q.text}",
                              f"Your answer (transcript): {(q.answer.transcript if q.answer else '') or '-'}"]
                    if q.feedback:
                        lines += [f"What worked: {q.feedback.worked}", f"What to fix: {q.feedback.fix}",
                                  f"Rehearse: {q.feedback.rehearse}"]
                        if q.feedback.example:
                            lines.append(f"Try opening with: {q.feedback.example}")
                    lines.append("")
                z.writestr(f"{folder}/attempt-{a.number}.txt", "\n".join(lines))
    buf.seek(0)
    log_event(current_user, "data_exported")
    db.session.commit()
    return send_file(buf, mimetype="application/zip", as_attachment=True,
                     download_name=f"defendme-data-{date.today().isoformat()}.zip")


@bp.route("/profile/delete", methods=["POST"])
@portal_required
def delete_account():
    if request.form.get("confirm") != "DELETE":
        flash("Type DELETE to confirm.")
        return redirect(url_for("portal.profile") + "#danger")
    user = current_user._get_current_object()
    email = user.email
    for d in list(user.defences):
        _delete_defence_storage(d)
    try:
        storage.delete([f.storage_key for f in user.files])
    except Exception as e:
        emails.admin_alert("Storage delete failed", f"Account {user.id}: {e}")
    log_event(None, "account_deleted")
    logout_user()
    db.session.delete(user)
    db.session.commit()
    emails.account_deleted_email(email)
    flash("Account deleted")
    return redirect(url_for("auth.login"))


@bp.route("/help")
@portal_required
def help():
    return render_template("portal/help.html")


@bp.app_template_filter("dmy")
def dmy(v):
    if not v:
        return ""
    if isinstance(v, datetime):
        v = v.date()
    return f"{v.day} {v:%b %Y}"


@bp.app_context_processor
def ctx():
    return {"WORK_TYPE_BY_ID": WORK_TYPE_BY_ID, "STATUS": {
        GENERATING: "Preparing your questions", IN_PROGRESS: "In progress", PROCESSING: "Preparing feedback",
        READY: "Feedback ready", FAILED: "Something went wrong", FILE_REJECTED: "File rejected",
        GEN_FAILED: "Questions not ready", "uploading": "Uploading"}}
