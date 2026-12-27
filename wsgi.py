"""
WSGI entrypoint for production servers (gunicorn / waitress / uWSGI).

Production usage:
    gunicorn --bind 0.0.0.0:5000 wsgi:app

Development usage (the existing project entry points still work):
    python main.py           # Flask GUI + voice listener (existing)
    python app.py            # Flask GUI only
    uvicorn api.mobile_api:app   # FastAPI mobile API only
"""

from __future__ import annotations

import logging
import os
import sys

logger = logging.getLogger(__name__)
_ROOT = os.path.dirname(os.path.abspath(__file__))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

# Load .env before anything else so config is consistent.
try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    if os.getenv("JAGUAR_ENV", "").lower() == "production":
        raise RuntimeError("python-dotenv is required in production.")


def create_app():
    """Build and return the Flask app, mounting the FastAPI mobile
    API at /mobile so a single gunicorn process serves both UIs."""
    from app import app as flask_app

    if os.getenv("JAGUAR_MOUNT_MOBILE_API", "0") == "1":
        try:
            from werkzeug.middleware.dispatcher import DispatcherMiddleware

            from api.mobile_api import app as fastapi_app
            from api.router_bridge import attach_mobile_api

            attach_mobile_api(flask_app, fastapi_app)
            if not isinstance(flask_app.wsgi_app, DispatcherMiddleware):
                raise TypeError(
                    "Mobile API mount did not take effect: wsgi_app unchanged."
                    f"got {type(flask_app.wsgi_app).__name__}."
                )
            print("[wsgi] FastAPI mobile API mounted at /mobile")
        except Exception:
            logger.exception("Failed to mount FastAPI mobile API")
            if os.getenv("JAGUAR_ENV", "").lower() == "production":
                raise SystemExit(
                    "JAGUAR_MOUNT_MOBILE_API=1 but the mobile API could not be "
                    "mounted. Install a2wsgi (pip install a2wsgi) or set "
                    "JAGUAR_MOUNT_MOBILE_API=0 and run uvicorn "
                    "api.mobile_api:app separately."
                )

    return flask_app


# WSGI servers (gunicorn, waitress) look for `app` by default.
app = create_app()
