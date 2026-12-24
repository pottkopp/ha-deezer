"""Die Flag-Entitäten - darauf baust du deine Automationen auf."""
from collections.abc import Callable

from homeassistant.components.binary_sensor import BinarySensorEntity, BinarySensorEntityDescription

from .entity import ArlEntity


def _flag(key: str, name: str, **kw) -> BinarySensorEntityDescription:
    # bewusst kein value_fn: nicht jede HA-Version kennt das Feld für BinarySensoren
    return BinarySensorEntityDescription(key=key, translation_key=key, name=name, **kw)


DESCRIPTIONS: tuple[BinarySensorEntityDescription, ...] = (
    # HAUPT-SIGNAL: True = alles in Ordnung, False = Handeln erforderlich
    _flag("arl_ok", "ARL gültig", device_class="running"),
    _flag("arl_expired_or_missing", "ARL abgelaufen oder fehlend", device_class="problem"),
    _flag("arl_expires_soon", "ARL läuft bald ab", device_class="problem"),
    _flag("relogin_needed", "Deezer-Login nötig", device_class="problem"),
    _flag("push_pending", "ARL wartet auf Übernahme in MA", device_class="problem"),
    _flag("restart_pending", "Integration neu laden nötig", device_class="problem"),
    _flag("ma_arl_invalid", "ARL in MA von Deezer abgelehnt", device_class="problem"),
    _flag("ma_source_problem", "Deezer-Quelle in MA gestört", device_class="problem"),
)


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = entry.runtime_data
    async_add_entities(ArlBinarySensor(coordinator, d) for d in DESCRIPTIONS)


class ArlBinarySensor(ArlEntity, BinarySensorEntity):
    entity_description: BinarySensorEntityDescription

    @property
    def is_on(self) -> bool | None:
        if not self.available:
            return None
        return bool((self.coordinator.data or {}).get(self.entity_description.key))

    @property
    def extra_state_attributes(self) -> dict:
        data = self.coordinator.data or {}
        return {
            "arl_code": data.get("arl_code"),
            "ma_status": data.get("ma_status"),
            "days_left": data.get("days_left"),
            "last_check": data.get("last_check"),
            "last_error": data.get("last_error"),
        }
