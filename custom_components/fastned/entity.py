"""Base entity of the Fastned integration."""

from typing import Any

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import FastnedCoordinator


class AccountEntity[C: FastnedCoordinator[Any]](CoordinatorEntity[C]):
    """An entity of the account device."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: C, key: str) -> None:
        """Attach the entity to the account device."""
        super().__init__(coordinator)
        self._attr_translation_key = key
        self._attr_unique_id = f"{coordinator.account_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.account_id)},
            entry_type=DeviceEntryType.SERVICE,
            manufacturer="Fastned",
            name="Fastned account",
        )
