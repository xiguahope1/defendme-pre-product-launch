import re

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from flask import Blueprint, current_app, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_user, logout_user

from . import emails
from .config import SOURCES
from .models import Acquisition, Profile, User, db, log_event, now
from .util import capture_acquisition, make_token, rate_limit, use_token

bp = Blueprint("auth", __name__)
ph = PasswordHasher()
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
DUMMY_HASH = ph.hash("not-a-real-password")


@bp.before_app_request
def _acq():
    capture_acquisition()


def _safe_next(n):
    return n if n and n.startswith("/product") and not n.startswith("//") else None


def _after_login(user):
    if user.email.lower() in current_app.config["ADMIN_EMAILS"] and not user.is_admin:
        user.is_admin = True
        db.session.commit()
    if not user.onboarded:
        return redirect(url_for("portal.onboarding"))
    return redirect(_safe_next(request.args.get("next")) or url_for("portal.dashboard"))


@bp.route("/signup", methods=["GET", "POST"])
@rate_limit("signup", 10, 600)
def signup():
    if current_user.is_authenticated:
        return redirect(url_for("portal.dashboard"))
    form = {"email": "", "source": "", "contact_ok": False}
    error = None
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        pw = request.form.get("password", "")
        form = {"email": email, "source": request.form.get("source", ""),
                "contact_ok": bool(request.form.get("contact_ok"))}
        if not EMAIL_RE.match(email):
            error = "Enter a valid email address."
        elif User.query.filter_by(email=email).first():
            error = "exists"
        elif len(pw) < 8:
            error = "Use at least 8 characters for your password."
        elif not request.form.get("terms"):
            error = "Tick the box to agree to the terms first."
        else:
            user = User(email=email, password_hash=ph.hash(pw), terms_accepted_at=now(),
                        contact_ok=form["contact_ok"],
                        is_admin=email in current_app.config["ADMIN_EMAILS"])
            db.session.add(user)
            db.session.flush()
            db.session.add(Profile(user_id=user.id, roles=[], firm_types=[]))
            ref = session.get("acq_ref")
            referrer = User.query.filter_by(referral_code=ref).first() if ref else None
            db.session.add(Acquisition(
                user_id=user.id, source=form["source"] if form["source"] in SOURCES else None,
                utm_source=session.get("acq_utm_source"), utm_medium=session.get("acq_utm_medium"),
                utm_campaign=session.get("acq_utm_campaign"), referral_code=ref,
                referred_by_user_id=referrer.id if referrer else None))
            raw = make_token(user, "verify", 72)
            log_event(user, "signup_completed", source_page=request.args.get("from", "signup"))
            db.session.commit()
            emails.verify_email(user, url_for("auth.verify", token=raw, _external=True))
            login_user(user, remember=True)
            return redirect(url_for("portal.onboarding"))
    return render_template("auth/signup.html", form=form, error=error, sources=SOURCES)


@bp.route("/login", methods=["GET", "POST"])
@rate_limit("login", 10, 300)
def login():
    if current_user.is_authenticated:
        return _after_login(current_user)
    error, email = None, ""
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        pw = request.form.get("password", "")
        user = User.query.filter_by(email=email).first()
        ok = False
        try:
            ok = ph.verify(user.password_hash if user else DUMMY_HASH, pw) and bool(user) and not user.deleted_at
        except VerificationError:
            ok = False
        if not ok:
            error = "Email or password is incorrect."
        else:
            if ph.check_needs_rehash(user.password_hash):
                user.password_hash = ph.hash(pw)
                db.session.commit()
            login_user(user, remember=True)
            return _after_login(user)
    return render_template("auth/login.html", error=error, email=email)


@bp.route("/logout", methods=["POST"])
def logout():
    logout_user()
    flash("Logged out")
    return redirect(url_for("auth.login"))


@bp.route("/verify/<token>")
def verify(token):
    user = use_token(token, "verify")
    if user:
        user.email_verified_at = now()
        db.session.commit()
        flash("Email confirmed")
    else:
        flash("That link has expired or was already used.")
    return redirect(url_for("portal.dashboard") if current_user.is_authenticated else url_for("auth.login"))


@bp.route("/reset", methods=["GET", "POST"])
@rate_limit("reset", 5, 600)
def reset():
    sent = False
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        user = User.query.filter_by(email=email).first()
        if user and not user.deleted_at:
            raw = make_token(user, "reset", 1)
            db.session.commit()
            emails.reset_email(user, url_for("auth.reset_confirm", token=raw, _external=True))
        sent = True  # same answer either way, so emails can't be probed
    return render_template("auth/reset.html", sent=sent)


@bp.route("/reset/<token>", methods=["GET", "POST"])
@rate_limit("reset2", 10, 600)
def reset_confirm(token):
    error = None
    if request.method == "POST":
        pw = request.form.get("password", "")
        if len(pw) < 8:
            error = "Use at least 8 characters for your password."
        else:
            user = use_token(token, "reset")
            if not user:
                error = "This link has expired or was already used. Ask for a new one."
            else:
                user.password_hash = ph.hash(pw)
                db.session.commit()
                flash("Password updated. Log in with your new password.")
                return redirect(url_for("auth.login"))
    return render_template("auth/reset_confirm.html", error=error)
