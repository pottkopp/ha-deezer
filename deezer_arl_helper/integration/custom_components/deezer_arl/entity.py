"""Gemeinsame Basis aller Entitaeten dieses Integrations."""
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import ArlCoordinator

DEVICE_INFO = DeviceInfo(
    identifiers={(DOMAIN, "deezer_arl_helper")},
    name="Deezer ARL Helper",
    manufacturer="Eigenbau",
    entry_type=DeviceEntryType.SERVICE,
    configuration_url=None,
)


class ArlEntity(CoordinatorEntity[ArlCoordinator]):
    _attr_has_entity_name = True

    def __init__(self, coordinator: ArlCoordinator, description: EntityDescription) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"deezer_arl_helper_{description.key}"
        self._attr_device_info = DEVICE_INFO

    @property
    def available(self) -> bool:
        return self.coordinator.last_update_success
