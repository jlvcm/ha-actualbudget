"""Platform for sensor integration."""

from __future__ import annotations

import datetime
import logging
from typing import Dict, Union

from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.components.sensor.const import SensorDeviceClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .actualbudget import RECENT_TRANSACTIONS_DAYS
from .const import CONFIG_PREFIX, CONFIG_UNIT, DEFAULT_ICON, DOMAIN
from .coordinator import ActualBudgetCoordinator

_LOGGER = logging.getLogger(__name__)

# HA only applies locale currency formatting (symbol prefix, decimals) when
# the unit is an ISO 4217 code, so translate common symbols users may have
# entered in older config entries.
SYMBOL_TO_ISO = {"$": "USD", "€": "EUR", "£": "GBP", "¥": "JPY"}


def normalize_unit(unit: str) -> str:
    return SYMBOL_TO_ISO.get(unit, unit)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up sensors from a config entry."""
    entry_data = hass.data[DOMAIN][config_entry.entry_id]
    coordinator: ActualBudgetCoordinator = entry_data["coordinator"]
    unique_source_id: str = entry_data["unique_source_id"]
    unit = normalize_unit(config_entry.data.get(CONFIG_UNIT, "USD"))
    prefix = config_entry.data.get(CONFIG_PREFIX)

    entities: list[SensorEntity] = [
        ActualBudgetLastSyncSensor(coordinator, unique_source_id, prefix),
        ActualBudgetLastAttemptSensor(coordinator, unique_source_id, prefix),
        ActualBudgetNetWorthSensor(coordinator, unit, unique_source_id, prefix),
        ActualBudgetMonthTotalSensor(
            coordinator, unit, unique_source_id, prefix, "budgeted"
        ),
        ActualBudgetMonthTotalSensor(
            coordinator, unit, unique_source_id, prefix, "spent"
        ),
        ActualBudgetOverspentSensor(coordinator, unique_source_id, prefix),
        ActualBudgetRecentTransactionsSensor(
            coordinator, unit, unique_source_id, prefix
        ),
    ]
    data = coordinator.data
    if data is not None:
        for name in data.accounts:
            entities.append(
                ActualBudgetAccountSensor(coordinator, name, unit, unique_source_id, prefix)
            )
        for name in data.budgets:
            entities.append(
                ActualBudgetBudgetSensor(coordinator, name, unit, unique_source_id, prefix)
            )
    async_add_entities(entities)


class ActualBudgetAccountSensor(CoordinatorEntity[ActualBudgetCoordinator], SensorEntity):
    """Account balance sensor backed by the coordinator snapshot."""

    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_suggested_display_precision = 2
    _attr_icon = DEFAULT_ICON

    def __init__(
        self,
        coordinator: ActualBudgetCoordinator,
        account_name: str,
        unit: str,
        unique_source_id: str,
        prefix: str | None,
    ) -> None:
        super().__init__(coordinator)
        self._account_name = account_name
        self._prefix = prefix
        self._attr_native_unit_of_measurement = unit
        self._attr_unit_of_measurement = unit
        self._attr_name = (
            f"{prefix}_{account_name}" if prefix else account_name
        )
        if prefix:
            self._attr_unique_id = (
                f"{DOMAIN}-{unique_source_id}-{prefix}-{account_name}".lower()
            )
        else:
            self._attr_unique_id = (
                f"{DOMAIN}-{unique_source_id}-{account_name}".lower()
            )

    @property
    def available(self) -> bool:
        return (
            super().available
            and self.coordinator.data is not None
            and self._account_name in self.coordinator.data.accounts
        )

    @property
    def native_value(self) -> float | None:
        data = self.coordinator.data
        if data is None:
            return None
        account = data.accounts.get(self._account_name)
        if account is None:
            return None
        return float(account.balance)

    @property
    def extra_state_attributes(self) -> Dict[str, Union[bool, int, str, None]]:
        data = self.coordinator.data
        account = data.accounts.get(self._account_name) if data else None
        if account is None:
            return {}
        return {
            "off_budget": account.off_budget,
            "closed": account.closed,
            "transaction_count": account.transaction_count,
            "last_transaction_date": account.last_transaction_date,
        }


class ActualBudgetBudgetSensor(CoordinatorEntity[ActualBudgetCoordinator], SensorEntity):
    """Budget category balance sensor backed by the coordinator snapshot."""

    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_suggested_display_precision = 2
    _attr_icon = DEFAULT_ICON

    def __init__(
        self,
        coordinator: ActualBudgetCoordinator,
        category_name: str,
        unit: str,
        unique_source_id: str,
        prefix: str | None,
    ) -> None:
        super().__init__(coordinator)
        self._category_name = category_name
        self._prefix = prefix
        self._attr_native_unit_of_measurement = unit
        self._attr_unit_of_measurement = unit
        base = f"budget_{category_name}"
        self._attr_name = f"{prefix}_{base}" if prefix else base
        if prefix:
            self._attr_unique_id = (
                f"{DOMAIN}-{unique_source_id}-{prefix}-budget-{category_name}".lower()
            )
        else:
            self._attr_unique_id = (
                f"{DOMAIN}-{unique_source_id}-budget-{category_name}".lower()
            )

    @property
    def available(self) -> bool:
        return (
            super().available
            and self.coordinator.data is not None
            and self._category_name in self.coordinator.data.budgets
        )

    @property
    def native_value(self) -> float | None:
        budget = self._current_budget()
        if budget is None:
            return None
        return float(round(budget.accumulated_balance, 2))

    @property
    def extra_state_attributes(self) -> Dict[str, Union[str, float, None]]:
        budget = self._current_budget()
        if budget is None:
            return {}
        now = datetime.datetime.now()
        months = [
            m
            for m in budget.months
            if datetime.datetime.strptime(m.month, "%Y%m") <= now
        ]
        if not months:
            return {}
        current = months[-1]
        attrs: Dict[str, Union[str, float, None]] = {
            "current_month": current.month,
            "current_budgeted": current.budgeted,
            "current_amount": current.budgeted,  # backward compat
            "current_spent": current.spent,
        }
        if len(months) > 1:
            previous = months[-2]
            attrs["previous_month"] = previous.month
            attrs["previous_budgeted"] = previous.budgeted
            attrs["previous_amount"] = previous.budgeted  # backward compat
            attrs["previous_spent"] = previous.spent
            attrs["total_amount"] = sum(m.budgeted or 0 for m in months)  # backward compat
        return attrs

    def _current_budget(self):
        data = self.coordinator.data
        if data is None:
            return None
        return data.budgets.get(self._category_name)


class ActualBudgetLastSyncSensor(CoordinatorEntity[ActualBudgetCoordinator], SensorEntity):
    """Exposes the coordinator's last successful refresh time as a timestamp sensor.

    Every coordinator refresh (poll or manual sync) updates this sensor's
    value, so cards bound to it always reflect the most recent sync attempt
    even when no account or budget value actually changed.
    """

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_icon = "mdi:cloud-sync"

    def __init__(
        self,
        coordinator: ActualBudgetCoordinator,
        unique_source_id: str,
        prefix: str | None,
    ) -> None:
        super().__init__(coordinator)
        base_name = "last_sync"
        self._attr_name = f"{prefix}_{base_name}" if prefix else base_name
        if prefix:
            self._attr_unique_id = (
                f"{DOMAIN}-{unique_source_id}-{prefix}-last-sync".lower()
            )
        else:
            self._attr_unique_id = (
                f"{DOMAIN}-{unique_source_id}-last-sync".lower()
            )

    @property
    def native_value(self):
        return self.coordinator.last_refresh

    @property
    def extra_state_attributes(self) -> Dict[str, Union[str, float, bool, None]]:
        return {"syncing": self.coordinator.syncing}

    @property
    def available(self) -> bool:
        return True


class ActualBudgetLastAttemptSensor(
    CoordinatorEntity[ActualBudgetCoordinator], SensorEntity
):
    """Timestamp of the last refresh *attempt*, successful or not.

    Comparing this against the last_sync sensor makes silent staleness
    visible: attempts keep ticking while successful syncs stop.
    """

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_icon = "mdi:cloud-refresh-variant"

    def __init__(
        self,
        coordinator: ActualBudgetCoordinator,
        unique_source_id: str,
        prefix: str | None,
    ) -> None:
        super().__init__(coordinator)
        base_name = "last_attempt"
        self._attr_name = f"{prefix}_{base_name}" if prefix else base_name
        if prefix:
            self._attr_unique_id = (
                f"{DOMAIN}-{unique_source_id}-{prefix}-last-attempt".lower()
            )
        else:
            self._attr_unique_id = f"{DOMAIN}-{unique_source_id}-last-attempt".lower()

    @property
    def native_value(self):
        return self.coordinator.last_attempt

    @property
    def extra_state_attributes(self) -> Dict[str, Union[str, float, bool, None]]:
        return {
            "syncing": self.coordinator.syncing,
            "last_update_duration_seconds": self.coordinator.last_update_duration,
            "last_error": self.coordinator.last_error,
        }

    @property
    def available(self) -> bool:
        return True


class ActualBudgetNetWorthSensor(
    CoordinatorEntity[ActualBudgetCoordinator], SensorEntity
):
    """Sum of all account balances, with on/off-budget totals as attributes."""

    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_suggested_display_precision = 2
    _attr_icon = DEFAULT_ICON

    def __init__(
        self,
        coordinator: ActualBudgetCoordinator,
        unit: str,
        unique_source_id: str,
        prefix: str | None,
    ) -> None:
        super().__init__(coordinator)
        self._attr_native_unit_of_measurement = unit
        self._attr_unit_of_measurement = unit
        base_name = "net_worth"
        self._attr_name = f"{prefix}_{base_name}" if prefix else base_name
        if prefix:
            self._attr_unique_id = (
                f"{DOMAIN}-{unique_source_id}-{prefix}-net-worth".lower()
            )
        else:
            self._attr_unique_id = f"{DOMAIN}-{unique_source_id}-net-worth".lower()

    def _totals(self) -> tuple[float, float] | None:
        data = self.coordinator.data
        if data is None:
            return None
        on_budget = sum(
            float(a.balance) for a in data.accounts.values() if not a.off_budget
        )
        off_budget = sum(
            float(a.balance) for a in data.accounts.values() if a.off_budget
        )
        return on_budget, off_budget

    @property
    def native_value(self) -> float | None:
        totals = self._totals()
        if totals is None:
            return None
        return round(totals[0] + totals[1], 2)

    @property
    def extra_state_attributes(self) -> Dict[str, float]:
        totals = self._totals()
        if totals is None:
            return {}
        return {
            "on_budget_total": round(totals[0], 2),
            "off_budget_total": round(totals[1], 2),
        }


def _current_months(data) -> list:
    """Return the latest elapsed BudgetMonth for each budget category."""
    now = datetime.datetime.now()
    months = []
    for budget in data.budgets.values():
        elapsed = [
            m
            for m in budget.months
            if datetime.datetime.strptime(m.month, "%Y%m") <= now
        ]
        if elapsed:
            months.append(elapsed[-1])
    return months


class ActualBudgetMonthTotalSensor(
    CoordinatorEntity[ActualBudgetCoordinator], SensorEntity
):
    """Aggregate of the current month's budgeted or spent amounts."""

    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_suggested_display_precision = 2
    _attr_icon = DEFAULT_ICON

    def __init__(
        self,
        coordinator: ActualBudgetCoordinator,
        unit: str,
        unique_source_id: str,
        prefix: str | None,
        kind: str,
    ) -> None:
        super().__init__(coordinator)
        if kind not in ("budgeted", "spent"):
            raise ValueError(f"Unknown month total kind: {kind}")
        self._kind = kind
        self._attr_native_unit_of_measurement = unit
        self._attr_unit_of_measurement = unit
        base_name = f"total_{kind}_this_month"
        self._attr_name = f"{prefix}_{base_name}" if prefix else base_name
        slug = f"total-{kind}-this-month"
        if prefix:
            self._attr_unique_id = (
                f"{DOMAIN}-{unique_source_id}-{prefix}-{slug}".lower()
            )
        else:
            self._attr_unique_id = f"{DOMAIN}-{unique_source_id}-{slug}".lower()

    @property
    def native_value(self) -> float | None:
        data = self.coordinator.data
        if data is None:
            return None
        months = _current_months(data)
        values = [getattr(m, self._kind) or 0 for m in months]
        return round(sum(values), 2)

    @property
    def extra_state_attributes(self) -> Dict[str, Union[str, None]]:
        data = self.coordinator.data
        if data is None:
            return {}
        now = datetime.datetime.now()
        return {"month": now.strftime("%Y%m")}


class ActualBudgetOverspentSensor(
    CoordinatorEntity[ActualBudgetCoordinator], SensorEntity
):
    """Count of budget categories whose accumulated balance is negative."""

    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:alert-circle-outline"

    def __init__(
        self,
        coordinator: ActualBudgetCoordinator,
        unique_source_id: str,
        prefix: str | None,
    ) -> None:
        super().__init__(coordinator)
        base_name = "overspent_categories"
        self._attr_name = f"{prefix}_{base_name}" if prefix else base_name
        if prefix:
            self._attr_unique_id = (
                f"{DOMAIN}-{unique_source_id}-{prefix}-overspent-categories".lower()
            )
        else:
            self._attr_unique_id = (
                f"{DOMAIN}-{unique_source_id}-overspent-categories".lower()
            )

    def _overspent(self) -> list[str] | None:
        data = self.coordinator.data
        if data is None:
            return None
        return sorted(
            name
            for name, budget in data.budgets.items()
            if budget.accumulated_balance < 0
        )

    @property
    def native_value(self) -> int | None:
        overspent = self._overspent()
        if overspent is None:
            return None
        return len(overspent)

    @property
    def extra_state_attributes(self) -> Dict[str, list[str]]:
        overspent = self._overspent()
        if overspent is None:
            return {}
        return {"categories": overspent}


class ActualBudgetRecentTransactionsSensor(
    CoordinatorEntity[ActualBudgetCoordinator], SensorEntity
):
    """Most recent transactions across all accounts.

    The state is the newest transaction date; the ``transactions`` attribute
    holds a list of the latest entries (newest first) with date, payee,
    account, amount, category, notes and cleared/pending/transfer flags.
    Designed to be rendered as a ledger with a markdown or template card.
    """

    _attr_icon = "mdi:format-list-bulleted"

    def __init__(
        self,
        coordinator: ActualBudgetCoordinator,
        unit: str,
        unique_source_id: str,
        prefix: str | None,
    ) -> None:
        super().__init__(coordinator)
        self._unit = unit
        base_name = "recent_transactions"
        self._attr_name = f"{prefix}_{base_name}" if prefix else base_name
        if prefix:
            self._attr_unique_id = (
                f"{DOMAIN}-{unique_source_id}-{prefix}-recent-transactions".lower()
            )
        else:
            self._attr_unique_id = (
                f"{DOMAIN}-{unique_source_id}-recent-transactions".lower()
            )

    def _transactions(self) -> list | None:
        data = self.coordinator.data
        if data is None:
            return None
        return data.recent_transactions

    @property
    def native_value(self) -> str | None:
        transactions = self._transactions()
        if transactions is None:
            return None
        return transactions[0].date if transactions else "none"

    @property
    def extra_state_attributes(self) -> Dict[str, Union[str, int, list, None]]:
        transactions = self._transactions()
        if transactions is None:
            return {}
        return {
            "transactions": [
                {
                    "date": t.date,
                    "payee": t.payee,
                    "account": t.account,
                    "amount": t.amount,
                    "category": t.category,
                    "notes": t.notes,
                    "cleared": t.cleared,
                    "pending": t.pending,
                    "transfer": t.transfer,
                }
                for t in transactions
            ],
            "count": len(transactions),
            "window_days": RECENT_TRANSACTIONS_DAYS,
            "unit": self._unit,
        }
