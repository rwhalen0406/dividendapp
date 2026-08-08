import os
import secrets

from dotenv import load_dotenv

load_dotenv()

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
DB_PATH = os.path.join(DATA_DIR, "dividendapp.db")
DEBUG_HTML_DIR = os.path.join(DATA_DIR, "debug_html")

# Saves the raw HTML fetched from stockanalysis.com on every refresh (success or
# failure) to DEBUG_HTML_DIR, so a parsing problem can be diagnosed from what the
# scraper actually saw without re-running curl by hand. Harmless to leave on --
# each page overwrites the previous pull, so this never grows unbounded.
SAVE_DEBUG_HTML = os.environ.get("SAVE_DEBUG_HTML", "true").strip().lower() in ("1", "true", "yes")

HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8080"))
FLASK_DEBUG = os.environ.get("FLASK_DEBUG", "false").strip().lower() in ("1", "true", "yes")

STALE_AFTER_HOURS = float(os.environ.get("STALE_AFTER_HOURS", "24"))
REFRESH_ALL_DELAY_SECONDS = float(os.environ.get("REFRESH_ALL_DELAY_SECONDS", "1.5"))
SCRAPER_USER_AGENT = os.environ.get("SCRAPER_USER_AGENT", "dividendapp/0.1 (personal use)")

STOCKANALYSIS_BASE = "https://stockanalysis.com"


def _get_or_create_secret_key():
    """Uses FLASK_SECRET_KEY if set; otherwise generates and persists a random one
    locally, so sessions survive a restart without ever committing a real secret to
    the repo."""
    env_key = os.environ.get("FLASK_SECRET_KEY", "").strip()
    if env_key:
        return env_key
    os.makedirs(DATA_DIR, exist_ok=True)
    key_path = os.path.join(DATA_DIR, ".flask_secret_key")
    if os.path.exists(key_path):
        with open(key_path) as f:
            return f.read().strip()
    key = secrets.token_hex(32)
    with open(key_path, "w") as f:
        f.write(key)
    return key


FLASK_SECRET_KEY = _get_or_create_secret_key()
