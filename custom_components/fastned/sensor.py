"""Sensors of the Fastned integration."""

from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, UnitOfEnergy, UnitOfPower

from .coordinator import (
    HistoryCoordinator,
    SessionCoordinator,
    start_of_day,
    start_of_year,
)
from .entity import AccountEntity

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

    from .coordinator import FastnedConfigEntry
    from .models import ActiveSession, PastSession


@dataclass(frozen=True, kw_only=True)
class SessionSensorDescription(SensorEntityDescription):
    """A value of the charging session."""

    value: Callable[[ActiveSession], float | datetime | None]


SESSION_SENSORS = (
    SessionSensorDescription(
        key="battery",
        device_class=SensorDeviceClass.BATTERY,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        value=lambda session: session.battery,
    ),
    SessionSensorDescription(
        key="charging_speed",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        suggested_unit_of_measurement=UnitOfPower.KILO_WATT,
        value=lambda session: session.power_w,
    ),
    SessionSensorDescription(
        key="energy_delivered",
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        value=lambda session: session.energy_wh,
    ),
    SessionSensorDescription(
        key="session_start",
        device_class=SensorDeviceClass.TIMESTAMP,
        value=lambda session: session.started,
    ),
)


# Each period of the totals, with the function that returns its start.
PERIODS = {"today": start_of_day, "this_year": start_of_year}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: FastnedConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the sensors of an account."""
    data = entry.runtime_data
    async_add_entities(
        SessionSensor(data.session, description) for description in SESSION_SENSORS
    )
    async_add_entities(
        sensor(data.history, period, start)
        for period, start in PERIODS.items()
        for sensor in (ChargedSensor, SpentSensor)
    )


class SessionSensor(AccountEntity[SessionCoordinator], SensorEntity):
    """A value of the charging session of an account."""

    def __init__(
        self, coordinator: SessionCoordinator, description: SessionSensorDescription
    ) -> None:
        """Set up the sensor."""
        super().__init__(coordinator, description.key)
        self.entity_description = description
        self._value = description.value

    @property
    def native_value(self) -> float | datetime | None:
        """Return the value, or None if there is no session."""
        session = self.coordinator.data
        return None if session is None else self._value(session)


class TotalSensor(AccountEntity[HistoryCoordinator], SensorEntity):
    """A total of the sessions that started in a period."""

    _attr_state_class = SensorStateClass.TOTAL
    _attr_suggested_display_precision = 2

    def __init__(
        self, coordinator: HistoryCoordinator, key: str, start: Callable[[], datetime]
    ) -> None:
        """Set up the sensor with the function that returns the start of its period."""
        super().__init__(coordinator, key)
        self._start = start

    @property
    def _sessions(self) -> list[PastSession]:
        """Return the sessions of the period."""
        # Home Assistant also reads the attributes when the first read failed.
        start = self._start()
        return [item for item in self.coordinator.data or [] if item.started >= start]

    @property
    def last_reset(self) -> datetime:
        """Return the start of the period."""
        return self._start()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the number of sessions, and how many have no cost yet."""
        sessions = self._sessions
        return {
            "sessions": len(sessions),
            "sessions_without_cost": sum(item.cost_minor is None for item in sessions),
        }


class ChargedSensor(TotalSensor):
    """The energy of the sessions of a period."""

    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR

    def __init__(
        self,
        coordinator: HistoryCoordinator,
        period: str,
        start: Callable[[], datetime],
    ) -> None:
        """Set up the sensor."""
        super().__init__(coordinator, f"charged_{period}", start)

    @property
    def native_value(self) -> float:
        """Return the energy."""
        return round(sum(item.energy_kwh or 0 for item in self._sessions), 3)


class SpentSensor(TotalSensor):
    """The cost of the sessions of a period, in the currency of Home Assistant."""

    _attr_device_class = SensorDeviceClass.MONETARY

    def __init__(
        self,
        coordinator: HistoryCoordinator,
        period: str,
        start: Callable[[], datetime],
    ) -> None:
        """Set up the sensor."""
        super().__init__(coordinator, f"spent_{period}", start)
        self._attr_native_unit_of_measurement = coordinator.hass.config.currency

    @property
    def _costs(self) -> Counter[str]:
        """Return the cost of the period in each currency."""
        costs: Counter[str] = Counter()
        for item in self._sessions:
            if item.cost_minor is not None and item.currency is not None:
                costs[item.currency] += item.cost_minor
        return costs

    @property
    def native_value(self) -> float:
        """Return the cost."""
        return self._costs[str(self.native_unit_of_measurement)] / 100

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the counts, and the costs that the total does not hold."""
        return super().extra_state_attributes | {
            "other_currencies": {
                currency: cost / 100
                for currency, cost in self._costs.items()
                if currency != self.native_unit_of_measurement
            }
        }
