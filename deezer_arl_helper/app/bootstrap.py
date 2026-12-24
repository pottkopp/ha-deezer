"""Legt die Begleit-Integration selbst in /config/custom_components ab.

Notwendig, weil der Supervisor keine Dateien ausserhalb von Git-Quellen kennt:
das Add-on bringt die Integration im Image mit und spiegelt sie in die HA-Konfiguration
(map: config:rw). Danach ist einmalig ein Core-Neustart noetig - das Add-on loest ihn
selbst aus, aber nur wenn sich die Version wirklich geaendert hat (kein Restart-Loop).
"""
import json
import logging
import os
import shutil
from pathlib import Path

import aiohttp

import store

LOG = logging.getLogger("bootstrap")

SRC_DIR = Path(os.environ.get("INTEGRATION_SRC", "/opt/helper/integration/custom_components/deezer_arl"))


def _ha_config_dir() -> Path:
    """Der Supervisor mountet die HA-Konfiguration je nach Manifest-Typ unter
    /config (alter 'config'-Typ) oder /homeassistant ('homeassistant_config').
    Erkannt wird der Mount ueber configuration.yaml - damit funktioniert beides."""
    if os.environ.get("HA_CONFIG_DIR"):
        return Path(os.environ["HA_CONFIG_DIR"])
    for candidate in ("/config", "/homeassistant"):
        if (Path(candidate) / "configuration.yaml").exists():
            return Path(candidate)
    return Path("/config")


DST_DIR = _ha_config_dir() / "custom_components/deezer_arl"
# Neuere Supervisor heissen 'supervisor', 'hassio' ist der Altname - beide probieren.
SUPERVISOR_BASES = [b for b in (os.environ.get("SUPERVISOR_API"), "http://supervisor", "http://hassio") if b]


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
    if DST_DIR.is_dir() and src_v == dst_v:
        store.write_state(integration_version=dst_v, core_restart_needed=False)
        return {"ok": True, "action": "aktuell", "version": dst_v}
    try:
        DST_DIR.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(SRC_DIR, DST_DIR, dirs_exist_ok=True)
    except OSError as exc:
        store.write_state(last_error=f"integration-copy: {exc}")
        return {"ok": False, "reason": str(exc)}
    store.write_state(integration_version=src_v, core_restart_needed=True)
    LOG.info("Integration %s -> %s kopiert (vorher: %s)", src_v, DST_DIR, dst_v or "nicht vorhanden")
    return {"ok": True, "action": "kopiert", "version": src_v, "restart_needed": True}


async def restart_core_if_needed(result: dict) -> bool:
    """Core-Neustart nur nach echtem Update - damit es keine Endlosschleife gibt."""
    if not result.get("restart_needed"):
        return False
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        LOG.warning("SUPERVISOR_TOKEN fehlt: Core-Neustart bitte manuell ausloesen")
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
                LOG.info("Core-Neustart angefordert ueber %s: HTTP %s", base, resp.status)
                store.write_state(core_restart_needed=False, core_restart_requested=store._now())
                return True
            last = f"{base}: HTTP {resp.status} {body[:120]}"
        except (aiohttp.ClientError, OSError) as exc:
            last = f"{base}: {exc}"
    LOG.warning("Core-Neustart nicht moeglich (%s) - HA Core bitte manuell neu starten", last)
        return False
