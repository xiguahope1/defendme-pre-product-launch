from flask import Blueprint, redirect, render_template, url_for

bp = Blueprint("public", __name__)


@bp.route("/")
def index():
    return redirect(url_for("portal.dashboard"))


@bp.route("/terms")
def terms():
    return render_template("public/legal.html", which="terms")


@bp.route("/privacy")
def privacy():
    return render_template("public/legal.html", which="privacy")
