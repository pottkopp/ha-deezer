"""Die 'eine Taste drücken'-Aktionen."""
import logging

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription

from .entity import ArlEntity

LOGGER = logging.getLogger(__name__)

DESCRIPTIONS: tuple[tuple[ButtonEntityDescription, str], ...] = (
    (ButtonEntityDescription(key="check", translation_key="check", name="ARL jetzt prüfen"), "/api/check"),
    (ButtonEntityDescription(key="renew", translation_key="renew", name="ARL jetzt erneuern"), "/api/renew"),
    (ButtonEntityDescription(key="ma_check", translation_key="ma_check", name="Deezer-Quelle in MA prüfen"), "/api/ma_arl_check"),
    (ButtonEntityDescription(key="ma_deep_check", translation_key="ma_deep_check", name="MA-Quelle neu laden und ARL nachweisen"), "/api/ma_deep_check"),
)


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = entry.runtime_data
    async_add_entities(ArlButton(coordinator, d, path) for d, path in DESCRIPTIONS)


class ArlButton(ArlEntity, ButtonEntity):
    def __init__(self, coordinator, description, path: str) -> None:
        super().__init__(coordinator, description)
        self._path = path

    async def async_press(self) -> None:
        try:
            result = await self.coordinator.trigger(self._path)
        except Exception as err:  # noqa: BLE001
            LOGGER.error("Helper-Aktion %s fehlgeschlagen: %s", self._path, err)
            return
        LOGGER.info("Helper-Aktion %s: %s", self._path, result)
        await self.coordinator.async_request_refresh()
