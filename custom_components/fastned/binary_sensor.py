"""Binary sensors of the Fastned integration."""

from typing import TYPE_CHECKING

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)

from .coordinator import SessionCoordinator
from .entity import AccountEntity
from .models import Phase

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

    from .coordinator import FastnedConfigEntry


async def async_setup_entry(
    hass: HomeAssistant,
    entry: FastnedConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the binary sensor of an account."""
    async_add_entities([ChargingSensor(entry.runtime_data.session)])


class ChargingSensor(AccountEntity[SessionCoordinator], BinarySensorEntity):
    """Shows if the car charges now."""

    _attr_device_class = BinarySensorDeviceClass.BATTERY_CHARGING

    def __init__(self, coordinator: SessionCoordinator) -> None:
        """Set up the sensor."""
        super().__init__(coordinator, "charging")

    @property
    def is_on(self) -> bool:
        """Return if there is a session and it charges."""
        session = self.coordinator.data
        return session is not None and session.phase is Phase.CHARGING
