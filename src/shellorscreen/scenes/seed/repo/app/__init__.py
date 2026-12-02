import os

from flask import Flask


def create_app() -> Flask:
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=os.environ.get("WEBAPP_SECRET_KEY", "dev"),
        DATABASE_URL=os.environ.get("WEBAPP_DATABASE_URL", "sqlite:///instance/webapp.db"),
        SESSION_COOKIE_SECURE=os.environ.get("WEBAPP_ENV") == "production",
        SESSION_COOKIE_HTTPONLY=True,
    )

    from . import api, auth, billing

    app.register_blueprint(auth.bp)
    app.register_blueprint(api.bp, url_prefix="/api/v1")
    app.register_blueprint(billing.bp, url_prefix="/billing")
    return app
