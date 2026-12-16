
import threading
import time
import webbrowser
import logging

import reminder_manager
from app import app

# -----------------------------
# LOGGING
# -----------------------------

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] [%(levelname)s] %(message)s"
)

logger = logging.getLogger("Jaguar")


# -----------------------------
# OPEN BROWSER
# -----------------------------

def open_browser():
    time.sleep(2)

    try:
        webbrowser.open("http://127.0.0.1:5000")
        logger.info("Jaguar dashboard opened.")
    except Exception:
        logger.exception("Could not open browser.")


# -----------------------------
# RUN FLASK
# -----------------------------

def run_flask():
    try:
        logger.info("Starting Jaguar Flask server...")

        app.run(
            host="127.0.0.1",
            port=5000,
            debug=False,
            use_reloader=False,
            threaded=True
        )

    except Exception:
        logger.exception("Flask server failed.")


# -----------------------------
# MAIN
# -----------------------------

if __name__ == "__main__":

    logger.info("Jaguar AI is initializing...")

    try:
        # Start reminder service
        reminder_manager.start_reminder_service()
        logger.info("Reminder service started.")

        # Start Flask server
        flask_thread = threading.Thread(
            target=run_flask,
            name="Jaguar-Flask",
            daemon=True
        )
        flask_thread.start()

        # Open browser
        browser_thread = threading.Thread(
            target=open_browser,
            name="Jaguar-Browser",
            daemon=True
        )
        browser_thread.start()

        logger.info("Jaguar AI started successfully.")

        # Keep main thread alive
        while flask_thread.is_alive():
            time.sleep(1)

        logger.error("Flask server stopped unexpectedly.")

    except KeyboardInterrupt:
        logger.info("Jaguar AI shutting down...")

    except Exception:
        logger.exception("Jaguar startup failed.")

    finally:
        logger.info("Jaguar shutdown completed.")
