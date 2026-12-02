import hashlib
import secrets
import threading
import time
from collections import defaultdict, deque
from datetime import timedelta
from functools import wraps

from flask import abort, current_app, redirect, render_template, request, session, url_for
from flask_login import current_user

from .models import AdminAccess, Token, db, now

# ---------- rate limiting (per IP, in memory; fine for a single web process) ----------
_hits = defaultdict(deque)
_lock = threading.Lock()


def rate_limit(key, limit, per_seconds):
    def deco(fn):
        @wraps(fn)
        def wrapper(*a, **kw):
            if request.method == "POST" and not current_app.config.get("TESTING"):
                ip = request.headers.get("X-Forwarded-For", request.remote_addr or "?").split(",")[0].strip()
                k = f"{key}:{ip}"
                t = time.time()
                with _lock:
                    q = _hits[k]
                    while q and q[0] < t - per_seconds:
                        q.popleft()
                    if len(q) >= limit:
                        return render_template("error.html", title="Too many tries",
                                               message="Please wait a few minutes and try again."), 429
                    q.append(t)
            return fn(*a, **kw)
        return wrapper
    return deco


# ---------- access control ----------
def portal_required(fn):
    """Logged in and finished onboarding."""
    @wraps(fn)
    def wrapper(*a, **kw):
        if not current_user.is_authenticated:
            return redirect(url_for("auth.login", next=request.path))
        if not current_user.onboarded:
            return redirect(url_for("portal.onboarding"))
        current_user.last_active_at = now()
        db.session.commit()
        return fn(*a, **kw)
    return wrapper


def admin_required(fn):
    @wraps(fn)
    def wrapper(*a, **kw):
        if not current_user.is_authenticated:
            return redirect(url_for("auth.login", next=request.path))
        if not current_user.is_admin:
            abort(404)
        db.session.add(AdminAccess(user_id=current_user.id, path=request.full_path[:300]))
        db.session.commit()
        return fn(*a, **kw)
    return wrapper


def owned_or_404(obj, user_id):
    if obj is None or (obj.user_id != user_id and not current_user.is_admin):
        abort(404)
    return obj


# ---------- tokens ----------
def make_token(user, kind, hours):
    raw = secrets.token_urlsafe(32)
    db.session.add(Token(user_id=user.id, kind=kind, token_hash=hashlib.sha256(raw.encode()).hexdigest(),
                         expires_at=now() + timedelta(hours=hours)))
    return raw


def use_token(raw, kind):
    h = hashlib.sha256((raw or "").encode()).hexdigest()
    t = Token.query.filter_by(token_hash=h, kind=kind).first()
    if not t or t.used_at or t.expires_at < now():
        return None
    t.used_at = now()
    return t.user


# ---------- acquisition ----------
UTM_KEYS = ("utm_source", "utm_medium", "utm_campaign", "ref")


def capture_acquisition():
    for k in UTM_KEYS:
        v = request.args.get(k)
        if v:
            session[f"acq_{k}"] = v[:120]
