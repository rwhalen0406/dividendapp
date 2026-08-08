import os
import secrets

from dotenv import load_dotenv

load_dotenv()

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
DB_PATH = os.path.join(DATA_DIR, "dividendapp.db")
DEBUG_DATA_DIR = os.path.join(DATA_DIR, "debug_data")

# Saves what yfinance actually returned (the price/dividend history DataFrame as CSV,
# and the best-effort .info dict as JSON) on every refresh, so a bad-looking result can
# be diagnosed from data/debug_data/ instead of guessing. Harmless to leave on -- each
# ticker overwrites its previous pull, so this never grows unbounded.
SAVE_DEBUG_DATA = os.environ.get("SAVE_DEBUG_DATA", "true").strip().lower() in ("1", "true", "yes")

HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8080"))
FLASK_DEBUG = os.environ.get("FLASK_DEBUG", "false").strip().lower() in ("1", "true", "yes")

STALE_AFTER_HOURS = float(os.environ.get("STALE_AFTER_HOURS", "24"))
REFRESH_ALL_DELAY_SECONDS = float(os.environ.get("REFRESH_ALL_DELAY_SECONDS", "1.5"))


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
