from datetime import datetime, timedelta, timezone

from flask import Blueprint, redirect, render_template, request, session, url_for

bp = Blueprint("auth", __name__)

MAX_FAILED_LOGINS = 5
RESET_LINK_TTL = timedelta(hours=1)


@bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        return render_template("login.html")
    email = request.form.get("email", "").strip().lower()
    user = find_user(email)
    if user is None or not check_password(user, request.form.get("password", "")):
        if user is not None:
            register_failed_login(user)
        return render_template("login.html", error="Wrong email or password."), 401
    session.clear()
    session["user_id"] = user.id
    session.permanent = bool(request.form.get("remember"))
    return redirect(url_for("auth.dashboard"))


@bp.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("auth.login"))


def reset_link_valid(issued_at: datetime) -> bool:
    return datetime.now(timezone.utc) - issued_at < RESET_LINK_TTL


def register_failed_login(user) -> None:
    user.failed_logins += 1
    if user.failed_logins >= MAX_FAILED_LOGINS:
        user.locked = True


def find_user(email):  # pragma: no cover - database access
    raise NotImplementedError


def check_password(user, password):  # pragma: no cover - database access
    raise NotImplementedError
