"""Legt die Begleit-Integration selbst in /config/custom_components ab.

Notwendig, weil der Supervisor keine Dateien ausserhalb von Git-Quellen kennt:
das Add-on bringt die Integration im Image mit und spiegelt sie in die HA-Konfiguration
(map: config:rw). Danach muss der Code neu importiert werden: die Begleit-Integration
macht das selbst (Reload ohne Core-Neustart); das Add-on wartet darauf und fordert
nur falls nötig einen Core-Neustart an - und nur bei echter Versionsänderung.
"""
import asyncio
import json
import logging
from datetime import datetime, timezone
import os
import time
import shutil
import socket
from pathlib import Path

import aiohttp

import store

LOG = logging.getLogger("bootstrap")

SRC_DIR = Path(os.environ.get("INTEGRATION_SRC", "/opt/helper/integration/custom_components/deezer_arl"))


def _ha_config_dir() -> Path:
    """Der Supervisor mountet die HA-Konfiguration je nach Manifest-Typ unter
    /config (alter 'config'-Typ) oder /homeassistant ('homeassistant_config').
    Erkannt wird der Mount über configuration.yaml - damit funktioniert beides."""
    if os.environ.get("HA_CONFIG_DIR"):
        return Path(os.environ["HA_CONFIG_DIR"])
    for candidate in ("/config", "/homeassistant"):
        if (Path(candidate) / "configuration.yaml").exists():
            return Path(candidate)
    return Path("/config")


DST_DIR = _ha_config_dir() / "custom_components/deezer_arl"
# Neuere Supervisor heissen 'supervisor', 'hassio' ist der Altname - beide probieren.
RESTART_COOLDOWN_S = 1800
RELOAD_WAIT_S = 300   # Zeit für den Selbst-Reload der Integration (ohne Core-Neustart)
RELOAD_POLL_S = 5
SUPERVISOR_BASES = [b for b in (os.environ.get("SUPERVISOR_API"), "http://supervisor", "http://hassio") if b]


def _local_ip() -> str:
    """Adresse, die HA Core erreichen kann: bei host_network ist das die Host-IP.
    Der UDP-Connect versendet kein Paket, er fragt nur das Routing ab."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 53))
            return sock.getsockname()[0]
    except OSError:
        return "localhost"


def _version(path: Path) -> str | None:
    try:
        return json.loads((path / "manifest.json").read_text(encoding="utf-8")).get("version")
    except (OSError, json.JSONDecodeError):
        return None


def sync_integration(enabled: bool) -> dict:
    if not SRC_DIR.is_dir():
        return {"ok": False, "reason": f"Integration nicht im Image gefunden: {SRC_DIR}"}
    if not enabled:
        return {"ok": False, "reason": "install_integration=false (Option)"}
    src_v, dst_v = _version(SRC_DIR), _version(DST_DIR)
    loaded_v = store.read_state().get("integration_loaded_version")
    if DST_DIR.is_dir() and src_v == dst_v:
        # Dateien sind aktuell - aber HA lädt neuen Integrations-Code erst nach einem
        # Core-Neustart. Welche Version WIRKLICH läuft, meldet die Integration selbst
        # (POST /api/restart_ack). Ohne diese Rückmeldung würde das Flag hier fälschlich
        # gelöscht und der ausstehende Neustart ginge verloren.
        pending = loaded_v != src_v
        store.write_state(integration_version=dst_v, core_restart_needed=pending)
        if pending:
            LOG.info(
                "Integration %s liegt in /config, aber HA hat %s geladen – Core-Neustart steht aus",
                src_v, loaded_v or "bisher keine Version zurückgemeldet",
            )
        return {"ok": True, "action": "aktuell", "version": dst_v, "restart_needed": pending}
    try:
        DST_DIR.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(SRC_DIR, DST_DIR, dirs_exist_ok=True)
    except OSError as exc:
        store.write_state(last_error=f"integration-copy: {exc}")
        return {"ok": False, "reason": str(exc)}
    store.write_state(integration_version=src_v, core_restart_needed=True)
    LOG.info("Integration %s -> %s kopiert (vorher: %s)", src_v, DST_DIR, dst_v or "nicht vorhanden")
    return {"ok": True, "action": "kopiert", "version": src_v, "restart_needed": True}


async def _post_json(url: str, token: str, payload: dict) -> tuple[int, str, str]:
    """HTTP-POST ohne Ausnahme: (status, antworttext, fehler). status 0 = nicht erreichbar."""
    try:
        async with aiohttp.ClientSession() as http:
            async with http.post(
                url, headers={"Authorization": f"Bearer {token}"}, json=payload
            ) as resp:
                return resp.status, (await resp.text()), ""
    except (aiohttp.ClientError, OSError) as exc:
        return 0, "", str(exc)


async def publish_discovery(port: int, api_token: str = "", service: str = "deezer_arl") -> dict:
    """Das Manifest deklariert 'discovery' nur - veröffentlicht werden muss die Meldung
    per Supervisor-API, sonst kann die Begleit-Integration nicht automatisch auftauchen.

    Aktuelle Supervisor-API ist POST /discovery mit {service, config}; der Absender leitet
    der Supervisor aus der Anfrage ab. Aeltere Stände nutzten POST /discovery/{service}/set
    mit {addon, enabled, config} - bleibt als Fallback enthalten, ein 404 probiert weiter.

    Achtung: api_token ist das Token DES HELPERS, sup_token das des Supervisors.
    Der Supervisor-Token hat Manager-Rechte und darf niemals in der Discovery landen."""
    sup_token = os.environ.get("SUPERVISOR_TOKEN")
    if not sup_token:
        return {"ok": False, "reason": "SUPERVISOR_TOKEN fehlt"}
    # Das Helper-Token liegt bereits im Add-on-Log; über die Discovery erspart es das
    # manuelle Abtippen im Config-Flow der Begleit-Integration.
    config = {"host": _local_ip(), "port": port, "token": api_token}
    attempts = (
        ("/discovery", {"service": service, "config": config}),
        (f"/discovery/{service}/set", {
            "addon": os.environ.get("HOSTNAME", "deezer_arl_helper"),
            "enabled": True,
            "config": config,
        }),
    )
    last = "kein Supervisor-Endpunkt"
    for base in SUPERVISOR_BASES:
        for path, payload in attempts:
            status, text, err = await _post_json(f"{base}{path}", sup_token, payload)
            if err:
                last = f"{base}{path}: {err}"
                break  # Basis nicht erreichbar, nächste Basis versuchen
            if status < 300:
                LOG.info("Discovery %s veröffentlicht über %s%s: %s:%s",
                         service, base, path, config["host"], port)
                return {"ok": True, "host": config["host"], "port": port, "endpoint": f"{base}{path}"}
            last = f"{base}{path}: HTTP {status} {text[:160]}"
            if status != 404:
                break  # 400/403 sind inhaltlich - ein anderes Format hilft nicht
    LOG.warning("Discovery nicht veröffentlicht (%s)", last)
    return {"ok": False, "reason": last}


async def wait_for_integration_reload(wanted: str | None) -> bool:
    """Die Begleit-Integration bemerkt eine neue installierte Version und lädt ihren
    Config-Eintrag selbst neu (ohne Core-Neustart); danach meldet sie ihre laufende
    Version über POST /api/restart_ack. Auf diese Rückmeldung wird gewartet."""
    if not wanted:
        return False
    deadline = time.monotonic() + RELOAD_WAIT_S
    while time.monotonic() < deadline:
        state = store.read_state()
        if state.get("integration_loaded_version") == wanted:
            store.write_state(core_restart_needed=False)
            LOG.info("Integration %s hat sich selbst neu geladen - Core-Neustart nicht nötig", wanted)
            return True
        await asyncio.sleep(RELOAD_POLL_S)
    LOG.info("Keine Rückmeldung der Integration innerhalb %.0f s", RELOAD_WAIT_S)
    return False


async def reload_or_restart_if_needed(result: dict, enabled: bool = True) -> bool:
    """Erst sanft neu laden (Integration), Core-Neustart nur als letzter Ausweg."""
    if not result.get("restart_needed"):
        return False
    if await wait_for_integration_reload(result.get("version")):
        return False
    if not enabled:
        LOG.info("auto_restart_core=false: Neustart nicht angefordert - restart_pending bleibt als Flag sichtbar")
        return False
    # Cooling-off: nicht bei jedem Add-on-Start erneut einen Core-Neustart ausloesen,
    # solange die Integration ihr ack nicht liefert (z.B. weil sie in /config fehlerhaft ist).
    last_req = store.read_state().get("core_restart_requested")
    if last_req:
        try:
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(str(last_req))).total_seconds()
            if age < RESTART_COOLDOWN_S:
                LOG.info("Core-Neustart vor %.0f Minuten angefordert - erneut in %.0f Minuten",
                         age / 60, (RESTART_COOLDOWN_S - age) / 60)
                return False
        except ValueError:
            pass
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        LOG.warning(
            "SUPERVISOR_TOKEN fehlt im Environment - läuft der Dienst ohne "
            "with-contenv-Shebang? Core-Neustart bitte manuell auslösen."
        )
        return False
    last = "kein Supervisor-Endpunkt erreichbar"
    for base in SUPERVISOR_BASES:
        try:
            async with aiohttp.ClientSession() as http:
                async with http.post(
                    f"{base}/core/restart",
                    headers={"Authorization": f"Bearer {token}"},
                ) as resp:
                    body = await resp.text()
            if resp.status < 300:
                LOG.info("Core-Neustart angefordert über %s: HTTP %s", base, resp.status)
                store.write_state(core_restart_needed=False, core_restart_requested=store._now())
                return True
            last = f"{base}: HTTP {resp.status} {body[:120]}"
        except (aiohttp.ClientError, OSError) as exc:
            last = f"{base}: {exc}"
    LOG.warning("Core-Neustart nicht möglich (%s) - HA Core bitte manuell neu starten", last)
    return False
