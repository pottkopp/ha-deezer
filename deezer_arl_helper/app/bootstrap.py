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
# ueber HA_CONFIG_DIR testbar; im Add-on ist das /config
DST_DIR = Path(os.environ.get("HA_CONFIG_DIR", "/config")) / "custom_components/deezer_arl"
SUPERVISOR = os.environ.get("SUPERVISOR_API", "http://hassio")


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
    try:
        async with aiohttp.ClientSession() as http:
            async with http.post(
                f"{SUPERVISOR}/core/restart",
                headers={"Authorization": f"Bearer {token}"},
            ) as resp:
                body = await resp.text()
        LOG.info("Core-Neustart angefordert: HTTP %s %s", resp.status, body[:120])
        store.write_state(core_restart_needed=False, core_restart_requested=store._now())
        return True
    except (aiohttp.ClientError, OSError) as exc:
        LOG.warning("Core-Neustart nicht moeglich: %s", exc)
        return False
