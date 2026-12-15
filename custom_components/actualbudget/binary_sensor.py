"""Platform for binary sensor integration."""

from __future__ import annotations

import logging
from typing import Dict, Union

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONFIG_PREFIX, DOMAIN
from .coordinator import ActualBudgetCoordinator

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up binary sensors from a config entry."""
    entry_data = hass.data[DOMAIN][config_entry.entry_id]
    coordinator: ActualBudgetCoordinator = entry_data["coordinator"]
    unique_source_id: str = entry_data["unique_source_id"]
    prefix = config_entry.data.get(CONFIG_PREFIX)

    async_add_entities(
        [ActualBudgetConnectionBinarySensor(coordinator, unique_source_id, prefix)]
    )


class ActualBudgetConnectionBinarySensor(
    CoordinatorEntity[ActualBudgetCoordinator], BinarySensorEntity
):
    """Reports whether the connection to the Actual server has a problem.

    The sensor is ON (problem) whenever the last coordinator refresh failed.
    Error classification, reconnect count and poll statistics are exposed as
    attributes so automations can alert on flaky connections.
    """

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_icon = "mdi:lan-check"

    def __init__(
        self,
        coordinator: ActualBudgetCoordinator,
        unique_source_id: str,
        prefix: str | None,
    ) -> None:
        super().__init__(coordinator)
        base_name = "connection"
        self._attr_name = f"{prefix}_{base_name}" if prefix else base_name
        if prefix:
            self._attr_unique_id = (
                f"{DOMAIN}-{unique_source_id}-{prefix}-connection".lower()
            )
        else:
            self._attr_unique_id = f"{DOMAIN}-{unique_source_id}-connection".lower()

    @property
    def is_on(self) -> bool:
        return not self.coordinator.last_update_success

    @property
    def available(self) -> bool:
        # Always available so the problem state remains visible even when the
        # underlying data fetch is failing.
        return True

    @property
    def extra_state_attributes(self) -> Dict[str, Union[str, int, float, None]]:
        coordinator = self.coordinator
        interval = coordinator.update_interval
        return {
            "error": coordinator.last_error,
            "reconnect_count": coordinator.reconnect_count,
            "update_interval_minutes": (
                interval.total_seconds() / 60 if interval is not None else None
            ),
            "last_update_duration_seconds": coordinator.last_update_duration,
        }
