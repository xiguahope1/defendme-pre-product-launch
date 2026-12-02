import logging
import os

from dotenv import load_dotenv

load_dotenv()

from flask import Flask, render_template  # noqa: E402
from flask_login import LoginManager  # noqa: E402
from flask_wtf.csrf import CSRFProtect  # noqa: E402

from .config import Config  # noqa: E402
from .models import User, db, init_db  # noqa: E402

login_manager = LoginManager()
csrf = CSRFProtect()


def create_app(config_overrides=None):
    app = Flask(__name__, instance_relative_config=True)
    app.config.from_object(Config)
    if config_overrides:
        app.config.update(config_overrides)
    os.makedirs(app.instance_path, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    db.init_app(app)
    csrf.init_app(app)
    login_manager.init_app(app)
    login_manager.login_view = "auth.login"
    login_manager.login_message = None

    @login_manager.user_loader
    def load_user(user_id):
        u = db.session.get(User, user_id)
        return u if u and not u.deleted_at else None

    from .admin import bp as admin_bp
    from .auth import bp as auth_bp
    from .portal import bp as portal_bp
    from .public import bp as public_bp

    app.register_blueprint(public_bp)
    app.register_blueprint(auth_bp, url_prefix="/product")
    app.register_blueprint(portal_bp, url_prefix="/product")
    app.register_blueprint(admin_bp, url_prefix="/product/admin")

    @app.errorhandler(404)
    def not_found(e):
        return render_template("error.html", title="Page not found",
                               message="That page doesn't exist, or it isn't yours to see."), 404

    @app.errorhandler(413)
    def too_large(e):
        return render_template("error.html", title="File too large",
                               message="This file is over 25 MB. Compress it, or upload only the section you want to defend."), 413

    @app.errorhandler(500)
    def server_error(e):
        return render_template("error.html", title="Something went wrong",
                               message="We're on it. Please try again in a minute."), 500

    @app.after_request
    def security_headers(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        resp.headers.setdefault("Permissions-Policy", "camera=(self), microphone=(self)")
        return resp

    from sqlalchemy.orm import configure_mappers
    configure_mappers()

    with app.app_context():
        init_db()

    if app.config["INLINE_WORKER"] and not app.config.get("TESTING"):
        from .jobs import start_inline_worker
        start_inline_worker(app)

    return app
