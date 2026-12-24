"""Deezer ARL Helper - Begleit-Integration zum Add-on."""
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

import json
import logging
from pathlib import Path

from homeassistant.helpers.aiohttp_client import async_get_clientsession

from homeassistant.core import ServiceCall

from .const import DOMAIN, PLATFORMS
from .coordinator import ArlCoordinator
from . import reload as selfreload

LOGGER = logging.getLogger(__name__)

type ArlConfigEntry = ConfigEntry[ArlCoordinator]


async def async_setup_entry(hass: HomeAssistant, entry: ArlConfigEntry) -> bool:
    coordinator = ArlCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    _schedule_restart_ack(hass, entry, coordinator)
    _register_reload_service(hass)
    await selfreload.maybe_self_reload(hass, entry, (coordinator.data or {}).get("integration_version"))
    return True


def _register_reload_service(hass) -> None:
    """Dienst deezer_arl.reload_self: Neuladen auf Wunsch, ohne Core-Neustart."""
    if hass.services.async_services().get(DOMAIN, {}).get("reload_self"):
        return

    async def handle(call: ServiceCall) -> None:
        entries = hass.config_entries.async_entries(DOMAIN)
        if not entries:
            LOGGER.warning("reload_self: kein Config-Eintrag für %s", DOMAIN)
            return
        await selfreload.self_reload(hass, entries[0], "Dienst reload_self aufgerufen")

    hass.services.async_register(DOMAIN, "reload_self", handle)
    LOGGER.debug("Dienst %s.reload_self bereitgestellt", DOMAIN)


def _own_version() -> str | None:
    return selfreload.own_version()


def _schedule_restart_ack(hass, entry, coordinator) -> None:
    """Dem Helper bestaetigen, dass genau diese Integrationsversion jetzt laeuft - der
    Helper loescht damit sein Flag 'restart_pending' erst nach echtem Neustart."""
    version = _own_version()
    if not version:
        return

    async def ack() -> None:
        try:
            async with async_get_clientsession(hass).post(
                f"{coordinator.base_url}/api/restart_ack",
                headers=coordinator._headers,
                json={"integration_version": version},
            ) as resp:
                LOGGER.debug("restart_ack HTTP %s: %s", resp.status, await resp.text())
        except Exception as err:  # noqa: BLE001
            LOGGER.debug("restart_ack fehlgeschlagen: %s", err)

    entry.async_create_task(hass, ack())


async def async_unload_entry(hass: HomeAssistant, entry: ArlConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
