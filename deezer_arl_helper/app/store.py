"""State + Secrets im /data-Verzeichnis des Add-ons (0600, nicht im Backup)."""
import json
import os
import tempfile
import threading
import time
from datetime import datetime, timezone

DATA = os.environ.get("HELPER_DATA", "/data")
STATE_FILE = os.path.join(DATA, "state.json")
SECRETS_FILE = os.path.join(DATA, "secrets.json")
PROFILE_DIR = os.path.join(DATA, "profile")

_lock = threading.Lock()

DEFAULT_STATE = {
    "arl_present": False,
    "arl_hash": None,
    "arl_valid": False,
    "arl_code": None,          # z.B. "arl_expired" von Deezers eigenem Autolog
    "expires_iso": None,
    "days_left": None,
    "profile_logged_in": False,
    "last_check": None,
    "last_renew": None,
    "last_push": None,
    "last_pushed_hash": None,
    "ma_status": None,         # loaded | auth_required | error | unknown
    "ma_instance": None,
    "last_error": None,
    "mode": "manual",
    "rotation_seen": False,
    "integration_version": None,
    "core_restart_needed": False,
    "core_restart_requested": None,
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _read_json(path: str, default: dict) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        merged = dict(default) if default else {}
        merged.update(data)
        return merged
    except FileNotFoundError:
        return dict(default) if default else {}
    except (json.JSONDecodeError, OSError):
        return dict(default) if default else {}


def _write_json(path: str, payload: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".tmp", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=1, ensure_ascii=False)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)          # atomar: kein halber State bei Absturz
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def read_state() -> dict:
    with _lock:
        state = _read_json(STATE_FILE, DEFAULT_STATE)
    # "helper_alive" ist bewusst nicht gespeichert: fällt der Helper um, zeigt die
    # Integration das über den Verbindungsfehler, nicht über einen alten Wert.
    state["helper_started_at"] = state.get("helper_started_at") or STARTED_AT
    state["state_age_s"] = int(time.time() - os.path.getmtime(STATE_FILE)) if os.path.exists(STATE_FILE) else None
    return state


def write_state(**changes) -> dict:
    with _lock:
        state = _read_json(STATE_FILE, DEFAULT_STATE)
        state.update(changes)
        _write_json(STATE_FILE, state)
    return state


def read_secrets() -> dict:
    """Deezer-Passwort nur, wenn der Nutzer 'speichern' ausdrücklich gewählt hat."""
    return _read_json(SECRETS_FILE, {})


def write_secrets(**changes) -> None:
    with _lock:
        secrets = _read_json(SECRETS_FILE, {})
        for key, value in changes.items():
            if value is None:
                secrets.pop(key, None)
            else:
                secrets[key] = value
        _write_json(SECRETS_FILE, secrets)


def derive_flags(state: dict, warn_days: int) -> dict:
    """Die abgeleiteten HA-Signale - hier zentral berechnet, damit Integration und
    Ingress-UI dieselbe Wahrheit sehen."""
    days = state.get("days_left")
    known_good = bool(state.get("arl_present")) and bool(state.get("arl_valid"))
    expiring = known_good and days is not None and days <= warn_days
    return {
        "arl_ok": known_good and not expiring,
        "arl_expired_or_missing": state.get("arl_present") is False or state.get("arl_valid") is False,
        "arl_expires_soon": bool(expiring),
        "relogin_needed": state.get("profile_logged_in") is False,
        # MA meldet seine Quelle: Status != loaded oder last_error gesetzt
        "ma_source_problem": bool(state.get("ma_last_error_key"))
        or (state.get("ma_status") not in (None, "loaded")),
        # nur True, wenn der MA-ARL aus der API lesbar war und Deezer ihn ablehnt
        "ma_arl_invalid": state.get("ma_arl_valid") is False,
        "push_pending": bool(state.get("arl_hash")) and state.get("arl_hash") != state.get("last_pushed_hash"),
        # steht nur auf True, wenn ein Integrations-Update ansteht und auto_restart_core=false ist
        "restart_pending": bool(state.get("core_restart_needed")),
    }


STARTED_AT = _now()
