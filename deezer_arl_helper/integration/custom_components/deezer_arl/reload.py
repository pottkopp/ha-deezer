"""Neuladen der Integration ohne Core-Neustart.

Warum nicht einfach der Neuestart-Knopf in HA: Home Assistant importiert die
Plattform-Module einer Integration über loader.Integration, und der bedient sich
an sys.modules (loader.py prüft f"{pkg_path}.{platform}" not in sys.modules).
Ein Reload des Config-Eintrags lädt also dieselben Module-Objekte, nur erneut
ausgeführt - geänderter Code auf der Festplatte würde ignoriert. Deshalb werden
vor dem Reload die eigenen Module und der Integrations-Cache entfernt.
"""
from __future__ import annotations

import logging
import sys
import time
from pathlib import Path

LOGGER = logging.getLogger(__name__)

GUARD_FILE = "deezer_arl.reload"
GUARD_SECONDS = 600  # dieselbe Zielversion nicht innerhalb von 10 Minuten erneut versuchen


def own_version() -> str | None:
    import json
    try:
        return json.loads((Path(__file__).parent / "manifest.json").read_text(encoding="utf-8")).get("version")
    except (OSError, ValueError):
        return None


def purge_own_modules() -> list[str]:
    """Eigene Module aus sys.modules werfen, damit der Reload neu importiert."""
    package = __package__ or "custom_components.deezer_arl"
    root = package.rsplit(".", 1)[0] if ".deezer_arl" not in package else package
    names = [n for n in list(sys.modules) if n == root or n.startswith(root + ".")]
    for name in names:
        del sys.modules[name]
    return names


def drop_integration_cache(hass) -> bool:
    """Cache-Eintrag des loaders entfernen (dort liegen die fertigen Plattform-Module)."""
    try:
        from homeassistant.loader import DATA_INTEGRATIONS
        key = DATA_INTEGRATIONS
    except Exception:  # noqa: BLE001 - ältere Stände: der Schlüssel heißt so
        key = "integrations"
    cache = hass.data.get(key) if isinstance(getattr(hass, "data", None), dict) else None
    if isinstance(cache, dict):
        removed = cache.pop("deezer_arl", None) is not None
        if not removed:
            for k in [k for k in cache if str(k).endswith("deezer_arl")]:
                cache.pop(k, None)
                removed = True
        return removed
    return False


def _guard_path(hass) -> Path:
    return Path(hass.config.path(GUARD_FILE))


def recent_attempt(hass, target: str) -> bool:
    try:
        raw = _guard_path(hass).read_text(encoding="utf-8").strip()
    except OSError:
        return False
    seen_target, _, stamp = raw.partition("|")
    if seen_target != target:
        return False
    try:
        return (time.time() - float(stamp)) < GUARD_SECONDS
    except ValueError:
        return True


def record_attempt(hass, target: str) -> None:
    try:
        _guard_path(hass).write_text(f"{target}|{time.time():.0f}", encoding="utf-8")
    except OSError as err:
        LOGGER.warning("Neuladen-Markierung nicht schreibbar: %s", err)


async def self_reload(hass, entry, reason: str, guard_target: str | None = None) -> bool:
    """Config-Eintrag entladen und wieder laden - ohne Core-Neustart.

    guard_target ist die Version, die erreicht werden soll: die Sperre wird genau
    dafür gesetzt, sonst würde jeder Poll erneut Reload versuchen."""
    entry_id = getattr(entry, "entry_id", None)
    if not entry_id:
        return False
    record_attempt(hass, str(guard_target or own_version() or ""))
    purged = purge_own_modules()
    dropped = drop_integration_cache(hass)
    LOGGER.info("Integration deezer_arl lädt sich neu (%s) - Module entfernt: %d, Integrations-Cache: %s",
                reason, len(purged), "ja" if dropped else "neu angelegt")
    await hass.config_entries.async_reload(entry_id)
    return True


async def maybe_self_reload(hass, entry, installed_version: str | None) -> bool:
    """Selbst neu laden, sobald das Add-on eine andere Integrationsversion installiert hat."""
    running = own_version()
    if not installed_version or not running or installed_version == running:
        return False
    if recent_attempt(hass, installed_version):
        LOGGER.debug("Neuladen auf %s bereits versucht - warte auf das Add-on", installed_version)
        return False
    LOGGER.info("Add-on bietet Integration %s an, geladen läuft %s", installed_version, running)
    return await self_reload(hass, entry, f"Add-on hat {installed_version} installiert",
                      guard_target=installed_version)
