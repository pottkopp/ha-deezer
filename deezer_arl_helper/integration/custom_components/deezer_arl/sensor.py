"""Zahlen/Daten um den ARL herum (Vorwarnung ist hier drin, nicht im Intervall-Raten)."""
from datetime import date, datetime

from homeassistant.components.sensor import SensorEntity, SensorEntityDescription
from homeassistant.const import EntityCategory, UnitOfTime

from .entity import ArlEntity

DESCRIPTIONS: tuple[SensorEntityDescription, ...] = (
    SensorEntityDescription(
        key="days_left",
        translation_key="days_left",
        name="ARL Restlaufzeit",
        native_unit_of_measurement=UnitOfTime.DAYS,
        entity_category=EntityCategory.DIAGNOSTIC,
        icon="mdi:calendar-clock",
    ),
    SensorEntityDescription(
        key="expires",
        translation_key="expires",
        name="ARL läuft ab",
        icon="mdi:calendar-end",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    SensorEntityDescription(
        key="ma_status",
        translation_key="ma_status",
        name="MA-Quellenstatus",
        entity_category=EntityCategory.DIAGNOSTIC,
        icon="mdi:music",
    ),
    SensorEntityDescription(
        key="ma_last_error_key",
        translation_key="ma_last_error",
        name="MA-Fehler an der Deezer-Quelle",
        entity_category=EntityCategory.DIAGNOSTIC,
        icon="mdi:alert-circle-outline",
    ),
    SensorEntityDescription(
        key="arl_code",
        translation_key="arl_code",
        name="Deezer-Fehlercode",
        entity_category=EntityCategory.DIAGNOSTIC,
        icon="mdi:alert-outline",
    ),
    SensorEntityDescription(
        key="arl_hash",
        translation_key="arl_hash",
        name="ARL-Fingerprint",
        entity_category=EntityCategory.DIAGNOSTIC,
        icon="mdi:fingerprint",
    ),
)


def status_attributes(data: dict) -> dict:
    """Was der letzte Blick auf MA ergeben hat - damit der Token-Status ohne
    Log lesen kann, wer ins Dashboard schaut."""
    return {
        "instanz": data.get("ma_instance"),
        "letzter_fehler": data.get("ma_last_error_key"),
        "fehlergrund": data.get("ma_last_error_reason"),
        "arl_aus_api_lesbar": data.get("ma_arl_readable"),
        "hinweis": data.get("ma_arl_note"),
        "tiefgeprueft": data.get("ma_check_deep"),
        "geprueft_am": data.get("ma_arl_checked_at"),
        "letzter_push": data.get("last_push"),
        "push_weg": data.get("ma_push_weg"),
    }


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = entry.runtime_data
    async_add_entities(ArlSensor(coordinator, d) for d in DESCRIPTIONS)


class ArlSensor(ArlEntity, SensorEntity):
    @property
    def native_value(self):
        data = self.coordinator.data or {}
        key = self.entity_description.key
        if key == "expires":
            raw = data.get("expires_iso")
            if not raw:
                return None
            try:
                return datetime.fromisoformat(raw).date()
            except ValueError:
                return raw
        if key == "days_left":
            value = data.get("days_left")
            return int(value) if isinstance(value, (int, float)) else None
        return data.get(key)

    @property
    def extra_state_attributes(self) -> dict:
        data = self.coordinator.data or {}
        attrs = {"last_check": data.get("last_check"), "state_age_s": data.get("state_age_s")}
        if self.entity_description.key in ("ma_status", "ma_last_error_key"):
            attrs.update(status_attributes(data))
        return attrs
