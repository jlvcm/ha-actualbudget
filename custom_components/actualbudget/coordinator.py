"""DataUpdateCoordinator for the ActualBudget integration."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
import time

from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .actualbudget import ActualBudget, BudgetData, classify_error

_LOGGER = logging.getLogger(__name__)

UPDATE_INTERVAL = timedelta(minutes=60)


class ActualBudgetCoordinator(DataUpdateCoordinator[BudgetData]):
    """Single source of truth for all ActualBudget sensor data."""

    def __init__(self, hass: HomeAssistant, api: ActualBudget) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name="ActualBudget",
            update_interval=UPDATE_INTERVAL,
        )
        self.api = api
        self.last_refresh: datetime | None = None
        self.last_attempt: datetime | None = None
        self.last_update_duration: float | None = None
        self.last_error: str | None = None
        self.syncing: bool = False

    @property
    def reconnect_count(self) -> int:
        """Number of times a new Actual session had to be established."""
        return self.api.reconnect_count

    def set_syncing(self, value: bool) -> None:
        """Update the syncing flag and push to listeners immediately."""
        if self.syncing == value:
            return
        self.syncing = value
        self.async_update_listeners()

    async def _async_update_data(self) -> BudgetData:
        self.last_attempt = datetime.now(timezone.utc)
        started = time.monotonic()
        try:
            data = await self.api.fetch_all()
        except Exception as err:
            self.last_error = classify_error(err)
            self.last_update_duration = time.monotonic() - started
            raise UpdateFailed(f"Error fetching ActualBudget data: {err}") from err
        self.last_refresh = datetime.now(timezone.utc)
        self.last_update_duration = time.monotonic() - started
        self.last_error = None
        return data
