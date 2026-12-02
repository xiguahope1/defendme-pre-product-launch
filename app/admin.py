"""Internal admin dashboard (PRD section 18). Numbers are computed live from the database.
Fine for hundreds of students; add the nightly daily_metrics job once it gets slow."""
import csv
import io
from collections import Counter, defaultdict
from datetime import date, timedelta

from flask import Blueprint, Response, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user

from . import storage
from .config import WORK_TYPE_BY_ID
from .models import (FAILED, FILE_REJECTED, GEN_FAILED, READY, AICall, Acquisition, Attempt, Defence, Event,
                     QuestionRating, Rating, User, db, now)
from .util import admin_required

bp = Blueprint("admin", __name__)


def _week_start(d):
    return d - timedelta(days=d.weekday())


def _pct(a, b):
    return round(100 * a / b) if b else 0


def _cost(c):
    cfg = current_app.config
    return (c.tokens_in or 0) / 1e6 * cfg["COST_IN_PER_MTOK"] + (c.tokens_out or 0) / 1e6 * cfg["COST_OUT_PER_MTOK"] \
        + (c.audio_seconds or 0) / 60 * cfg["COST_TRANSCRIBE_PER_MIN"]


@bp.route("/")
@admin_required
def index():
    rng = 7 if request.args.get("range") == "7" else 30
    today = date.today()
    users = User.query.filter(User.deleted_at.is_(None)).all()
    students = [u for u in users if u.onboarded]
    events = Event.query.filter(Event.created_at >= now() - timedelta(days=90)).all()
    by_name = defaultdict(list)
    for e in events:
        by_name[e.name].append(e)

    onboard_day = {e.user_id: e.created_at.date() for e in by_name["onboarding_completed"]}
    active = defaultdict(set)  # day -> users who recorded an answer
    for e in by_name["answer_recorded"]:
        active[e.created_at.date()].add(e.user_id)

    def new_between(a, b):
        return sum(1 for d in onboard_day.values() if a <= d < b)

    nwk, pwk = new_between(today - timedelta(days=6), today + timedelta(days=1)), \
        new_between(today - timedelta(days=13), today - timedelta(days=6))
    weekly_active = set().union(*[active[today - timedelta(days=i)] for i in range(7)])

    attempts = Attempt.query.all()
    started = [a for a in attempts if a.status not in (FILE_REJECTED, GEN_FAILED, "generating_questions")]
    ready = [a for a in attempts if a.status == READY]
    start_cut = today - timedelta(days=rng - 1)
    done_range = [a for a in ready if a.feedback_ready_at and a.feedback_ready_at.date() >= start_cut]
    completed_by_user = Counter(a.defence.user_id for a in ready)
    repeat = _pct(sum(1 for v in completed_by_user.values() if v >= 2), len(completed_by_user))
    acq = Acquisition.query.all()
    referral = _pct(sum(1 for x in acq if x.referred_by_user_id), len(acq))

    daily = []
    for i in range(rng):
        d = start_cut + timedelta(days=i)
        daily.append({"d": f"{d.day} {d:%b}", "new": sum(1 for v in onboard_day.values() if v == d),
                      "act": len(active[d])})
    weeks = []
    ws = _week_start(today)
    for w in range(7, -1, -1):
        a0 = ws - timedelta(weeks=w)
        weeks.append({"d": f"{a0.day} {a0:%b}", "v": sum(1 for a in ready if a.feedback_ready_at
                                                         and a0 <= a.feedback_ready_at.date() < a0 + timedelta(days=7))})

    cohorts = []
    for w in range(4, -1, -1):
        a0 = ws - timedelta(weeks=w)
        members = [u for u, d in onboard_day.items() if a0 <= d < a0 + timedelta(days=7)]
        row = []
        for k in range(5):
            k0 = a0 + timedelta(weeks=k)
            if k0 > today:
                row.append(None)
                continue
            act_k = set().union(*[active[k0 + timedelta(days=i)] for i in range(7)])
            row.append(_pct(len([m for m in members if m in act_k]), len(members)))
        cohorts.append((f"Week of {a0.day} {a0:%b}", len(members), row))

    users_with = lambda pred: len({a.defence.user_id for a in attempts if pred(a)})  # noqa: E731
    funnel = [
        ("Signed up", len(users)),
        ("Finished profile", len(students)),
        ("Started a defence", len({d.user_id for d in Defence.query.all()})),
        ("Recorded answer 1", users_with(lambda a: a.answered_count() > 0)),
        ("Finished all 8", users_with(lambda a: a.finished_at is not None)),
        ("Viewed feedback", users_with(lambda a: a.feedback_viewed_at is not None)),
        ("Second defence", sum(1 for u in users if len(u.defences) >= 2 or sum(len(d.attempts) for d in u.defences) >= 2)),
    ]
    drop = Counter(int(e.properties.get("last_question_reached", 0)) for e in by_name["defence_abandoned"])
    drop_rows = [(f"Question {i}", drop.get(i, 0)) for i in range(1, 9)]
    types = Counter(WORK_TYPE_BY_ID.get(d.work_type, {}).get("label", d.work_type) for d in Defence.query.all())
    unis = Counter((u.profile.university or "Not set") for u in students if u.profile)
    sources = Counter((x.source or "Not given") for x in acq)
    rejects = Counter(e.properties.get("reason", "?") for e in by_name["file_rejected"])
    answer_lens = [e.properties.get("duration", 0) for e in by_name["answer_recorded"]]

    ratings = Rating.query.all()
    qr = QuestionRating.query.all()
    nps_vals = [r.nps for r in ratings if r.nps is not None]
    nps = round(100 * (sum(1 for v in nps_vals if v >= 9) - sum(1 for v in nps_vals if v <= 6)) / len(nps_vals)) if nps_vals else None
    angle = defaultdict(lambda: [0, 0])
    for r in qr:
        k = (r.question.angle or "other").capitalize()
        angle[k][1] += 1
        angle[k][0] += 1 if r.realistic else 0
    angle_rows = sorted(((k, _pct(v[0], v[1])) for k, v in angle.items()), key=lambda x: -x[1])
    comments = sorted([r for r in ratings if r.comment], key=lambda r: r.created_at, reverse=True)[:8]

    ttf = [(a.feedback_ready_at - a.finished_at).total_seconds() / 60 for a in ready if a.finished_at and a.feedback_ready_at]
    month0 = now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    calls = AICall.query.filter(AICall.created_at >= month0).all()
    ai_cost = sum(_cost(c) for c in calls if c.kind != "transcription")
    tr_cost = sum(_cost(c) for c in calls if c.kind == "transcription")
    ready_month = sum(1 for a in ready if a.feedback_ready_at and a.feedback_ready_at >= month0)

    sessions = sorted(attempts, key=lambda a: a.created_at, reverse=True)[:100]
    q = (request.args.get("q") or "").strip().lower()
    student_rows = [u for u in students if not q or q in ((u.profile.full_name or "") + " " + (u.profile.university or "") + " " + u.email).lower()]

    return render_template(
        "admin/index.html", rng=rng, q=q,
        tiles=dict(total=len(students), nwk=nwk, wow=(_pct(nwk - pwk, pwk) if pwk else None),
                   active_today=len(active[today]), weekly_active=len(weekly_active),
                   done=len(done_range), completion=_pct(len(ready), len(started)), repeat=repeat, referral=referral),
        daily=daily, weeks=weeks, cohorts=cohorts, funnel=funnel, drop_rows=drop_rows,
        types=types.most_common(), unis=unis.most_common(10), sources=sources.most_common(),
        rejects=rejects.most_common(), avg_answer=round(sum(answer_lens) / len(answer_lens)) if answer_lens else 0,
        rerecords=sum(int(e.properties.get("rerecord_count", 0) > 0) for e in by_name["answer_recorded"]),
        fb=dict(very=_pct(sum(1 for r in ratings if r.usefulness == "very"), len(ratings)), nps=nps,
                realistic=_pct(sum(1 for r in qr if r.realistic), len(qr)), count=len(ratings)),
        angle_rows=angle_rows, comments=comments,
        ops=dict(ttf=round(sum(ttf) / len(ttf), 1) if ttf else None,
                 failed=_pct(sum(1 for a in attempts if a.status == FAILED), len(started)),
                 ai_cost=ai_cost, tr_cost=tr_cost, per=((ai_cost + tr_cost) / ready_month) if ready_month else None),
        sessions=sessions, students=student_rows)


@bp.route("/session/<attempt_id>")
@admin_required
def session_detail(attempt_id):
    a = db.session.get(Attempt, attempt_id) or abort(404)
    d = a.defence
    excerpt = (d.file.extracted_text or "")[:3000] if d.file else ""
    return render_template("admin/session.html", a=a, d=d, excerpt=excerpt)


@bp.route("/session/<attempt_id>/file")
@admin_required
def session_file(attempt_id):
    a = db.session.get(Attempt, attempt_id) or abort(404)
    if not a.defence.file:
        abort(404)
    return redirect(storage.signed_url(a.defence.file.storage_key))


@bp.route("/users/<user_id>/delete", methods=["POST"])
@admin_required
def delete_user(user_id):
    u = db.session.get(User, user_id) or abort(404)
    if u.id == current_user.id:
        flash("You can't delete your own admin account here.")
        return redirect(url_for("admin.index"))
    if request.form.get("confirm") != u.email:
        flash("Type the student's email to confirm.")
        return redirect(url_for("admin.index") + "#students")
    keys = [f.storage_key for f in u.files]
    for d in u.defences:
        for a in d.attempts:
            keys += [q.answer.storage_key for q in a.questions if q.answer and q.answer.storage_key]
    try:
        storage.delete(keys)
    except Exception as e:
        current_app.logger.error("admin delete storage failed: %s", e)
    db.session.delete(u)
    db.session.commit()
    flash("Student and all their data deleted")
    return redirect(url_for("admin.index") + "#students")


def _csv(name, header, rows):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(header)
    w.writerows(rows)
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename=defendme-{name}-{date.today()}.csv"})


@bp.route("/export/<kind>.csv")
@admin_required
def export(kind):
    if kind == "sessions":
        rows = []
        for a in Attempt.query.order_by(Attempt.created_at.desc()).all():
            d, u = a.defence, a.defence.user
            mins = round((a.finished_at - a.started_at).total_seconds() / 60, 1) if a.finished_at and a.started_at else ""
            rows.append([a.id, a.created_at.isoformat(timespec="minutes"), u.profile.full_name if u.profile else "",
                         u.profile.university if u.profile else "", d.work_type, a.number, a.status, mins,
                         a.rating.usefulness if a.rating else "", a.rating.nps if a.rating else ""])
        return _csv("sessions", ["attempt_id", "created", "student", "university", "work_type", "attempt", "status",
                                 "minutes", "usefulness", "nps"], rows)
    if kind == "students":
        rows = [[u.id, u.email, u.profile.full_name if u.profile else "", (u.profile.linkedin_url or "") if u.profile else "",
                 u.profile.university if u.profile else "",
                 u.profile.year_of_study if u.profile else "", "; ".join(u.profile.roles or []) if u.profile else "",
                 u.created_at.date().isoformat(), len(u.defences),
                 u.last_active_at.date().isoformat() if u.last_active_at else "",
                 u.acquisition.source if u.acquisition else "", u.contact_ok]
                for u in User.query.filter(User.deleted_at.is_(None)).all()]
        return _csv("students", ["user_id", "email", "name", "linkedin", "university", "year", "roles", "joined", "defences",
                                 "last_active", "source", "contact_ok"], rows)
    if kind == "ratings":
        rows = [[r.attempt_id, r.created_at.isoformat(timespec="minutes"), r.usefulness, r.nps, r.comment or ""]
                for r in Rating.query.order_by(Rating.created_at.desc()).all()]
        return _csv("ratings", ["attempt_id", "created", "usefulness", "nps", "comment"], rows)
    abort(404)
