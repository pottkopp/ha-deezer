"""Holt den Zustand vom Deezer-ARL-Helper-Add-on (GET /api/state)."""
import asyncio
from datetime import timedelta
import logging

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from . import reload as selfreload
from .const import CONF_TOKEN, CONF_URL, DOMAIN

LOGGER = logging.getLogger(__name__)
UPDATE_INTERVAL = timedelta(minutes=2)


class ArlCoordinator(DataUpdateCoordinator[dict]):
    def __init__(self, hass: HomeAssistant, config_entry) -> None:
        super().__init__(hass, LOGGER, name=DOMAIN, update_interval=UPDATE_INTERVAL)
        self.base_url = str(config_entry.data[CONF_URL]).rstrip("/")
        self.token = str(config_entry.data[CONF_TOKEN])

    @property
    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.token}"}

    async def _async_update_data(self) -> dict:
        session = async_get_clientsession(self.hass)
        try:
            async with session.get(f"{self.base_url}/api/state", headers=self._headers) as resp:
                if resp.status == 401:
                    raise UpdateFailed("Token abgelehnt - API-Token des Add-ons prüfen")
                if resp.status != 200:
                    raise UpdateFailed(f"HTTP {resp.status}")
                data = await resp.json()
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise UpdateFailed("Helper nicht erreichbar (läuft das Add-on?)") from err
        if not data.get("helper_alive"):
            raise UpdateFailed("Helper antwortet nicht")
        # Neue Integrationsdateien landen erst nach einem Reload in sys.modules -
        # der Coordinator erkennt die Version des Add-ons und lädt sich selbst neu.
        await selfreload.maybe_self_reload(self.hass, self.config_entry, data.get("integration_version"))
        return data

    async def trigger(self, command: str) -> dict:
        """Aktionen des Add-ons anstossen (check / renew)."""
        session = async_get_clientsession(self.hass)
        async with session.post(f"{self.base_url}{command}", headers=self._headers, json={}) as resp:
            return await resp.json()
