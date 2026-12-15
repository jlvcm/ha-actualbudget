"""API to ActualBudget."""

from __future__ import annotations

import pathlib
from dataclasses import dataclass, field
from decimal import Decimal
import datetime
import logging
import threading
from typing import Any, Dict, List, Mapping

from sqlalchemy import func

from actual import Actual
from actual.database import Transactions
from actual.exceptions import (
    AuthorizationError,
    InvalidFile,
    InvalidZipFile,
    UnknownFileId,
)
from actual.budgets import get_budget_history
from actual.queries import (
    get_accounts,
    get_budgets,
    get_category,
    get_transactions,
)
from requests.exceptions import ConnectionError, SSLError

from .const import CONFIG_CERT, CONFIG_SKIP_VALIDATE_CERT


_LOGGER = logging.getLogger(__name__)

SESSION_TIMEOUT = datetime.timedelta(minutes=30)

RECENT_TRANSACTIONS_DAYS = 30
RECENT_TRANSACTIONS_LIMIT = 25


def resolve_cert(data: Mapping[str, Any]) -> str | bool | None:
    """Translate config entry data into actualpy's ``cert`` argument.

    ``False`` disables certificate verification, a string is a path to a
    custom certificate, and ``None`` keeps the default verification.
    Typing ``SKIP`` in the certificate field is kept as a legacy way to
    disable verification.
    """
    cert = (data.get(CONFIG_CERT) or "").strip()
    if data.get(CONFIG_SKIP_VALIDATE_CERT) or cert.upper() == "SKIP":
        return False
    return cert or None


@dataclass
class BudgetMonth:
    month: str
    budgeted: float | None
    spent: float | None


@dataclass
class Budget:
    name: str
    months: List[BudgetMonth] = field(default_factory=list)
    accumulated_balance: Decimal = Decimal(0)


@dataclass
class Account:
    name: str | None
    balance: Decimal
    off_budget: bool = False
    closed: bool = False
    transaction_count: int | None = None
    last_transaction_date: str | None = None


def classify_error(err: BaseException) -> str:
    """Map an exception to the connection error taxonomy used by config flow."""
    if isinstance(err, SSLError):
        return "failed_ssl"
    if isinstance(err, ConnectionError):
        return "failed_connection"
    if isinstance(err, AuthorizationError):
        return "failed_auth"
    if isinstance(err, (UnknownFileId, InvalidFile, InvalidZipFile)):
        return "failed_file"
    return "unknown"


@dataclass
class Transaction:
    date: str
    payee: str | None
    account: str | None
    amount: float
    category: str | None = None
    notes: str | None = None
    cleared: bool = False
    pending: bool = False
    transfer: bool = False


@dataclass
class BudgetData:
    """Snapshot of all accounts and budgets at a point in time."""

    accounts: Dict[str, Account] = field(default_factory=dict)
    budgets: Dict[str, Budget] = field(default_factory=dict)
    recent_transactions: List[Transaction] = field(default_factory=list)


class ActualBudget:
    """Interface to an Actual Budget server.

    All blocking operations must run in the executor via hass.async_add_executor_job.
    A reentrant lock serializes access to the Actual session so concurrent
    refreshes (e.g. poll + manual sync) don't corrupt SQLAlchemy state.
    """

    def __init__(self, hass, endpoint, password, file, cert, encrypt_password):
        self.hass = hass
        self.endpoint = endpoint
        self.password = password
        self.file = file
        self.cert = cert
        self.encrypt_password = encrypt_password
        self.actual: Actual | None = None
        self.file_id = None
        self.session_started_at = datetime.datetime.now()
        self.reconnect_count: int = 0
        self._lock = threading.RLock()

    def _ensure_session(self):
        """Return a valid Actual session, creating one if needed.

        Caller must already hold self._lock.
        """
        now = datetime.datetime.now()
        if self.actual and self.session_started_at + SESSION_TIMEOUT < now:
            try:
                self.actual.__exit__(None, None, None)
            except Exception as err:
                _LOGGER.warning("Error closing stale Actual session: %s", err)
            self.actual = None

        if self.actual:
            try:
                result = self.actual.validate()
                if not result.data.validated:
                    raise RuntimeError("Session not validated")
            except Exception as err:
                _LOGGER.warning("Existing Actual session invalid, reconnecting: %s", err)
                self.actual = None

        if not self.actual:
            self.actual = self._create_session()
            self.session_started_at = now
            self.reconnect_count += 1

        return self.actual.session

    def _create_session(self) -> Actual:
        actual = Actual(
            base_url=self.endpoint,
            password=self.password,
            cert=self.cert,
            encryption_password=self.encrypt_password,
            file=self.file,
        )
        self.file_id = str(actual._file.file_id)
        actual._data_dir = (
            pathlib.Path(self.hass.config.path("actualbudget")) / f"{self.file_id}"
        )
        _LOGGER.debug(f"Creating budget file on folder {actual._data_dir}")
        actual.__enter__()
        result = actual.validate()
        if not result.data.validated:
            raise RuntimeError("Session not validated")
        return actual

    # -- bulk fetch ---------------------------------------------------------

    async def fetch_all(self) -> BudgetData:
        """Fetch all accounts and budgets in a single session lock acquisition."""
        return await self.hass.async_add_executor_job(self._fetch_all_sync)

    def _fetch_all_sync(self) -> BudgetData:
        with self._lock:
            session = self._ensure_session()
            today = datetime.date.today()

            data = BudgetData()

            for account in get_accounts(session):
                if account.name is None:
                    continue
                data.accounts[account.name] = Account(
                    name=account.name,
                    balance=account.balance,
                    off_budget=bool(account.offbudget),
                    closed=bool(account.closed),
                    transaction_count=self._transaction_count(session, account.id),
                    last_transaction_date=self._last_transaction_date(
                        session, account.id
                    ),
                )

            budgets_by_name: Dict[str, Budget] = {}
            for raw in get_budgets(session):
                if not raw.category:
                    continue
                name = str(raw.category.name)
                if name not in budgets_by_name:
                    budgets_by_name[name] = Budget(name=name)
                budgeted = None if not raw.amount else float(raw.amount) / 100
                spent = float(raw.balance)
                budgets_by_name[name].months.append(
                    BudgetMonth(month=str(raw.month), budgeted=budgeted, spent=spent)
                )

            # Compute the budget history once and reuse it for every category.
            # get_accumulated_budgeted_balance() recomputes the full history for
            # each call, which is O(categories * months) and can take minutes on
            # realistic budgets (see issue #56).
            history = get_budget_history(session, today)
            last_budget = history[-1] if history else None
            for name, budget in budgets_by_name.items():
                budget.months.sort(key=lambda m: m.month)
                try:
                    if last_budget is None:
                        budget.accumulated_balance = Decimal(0)
                    else:
                        category = get_category(session, name)
                        entry = last_budget.from_category(category)
                        budget.accumulated_balance = (
                            entry.accumulated_balance
                            if entry is not None
                            else Decimal(0)
                        )
                except (AttributeError, TypeError):
                    budget.accumulated_balance = Decimal(0)

            data.budgets = budgets_by_name
            data.recent_transactions = self._fetch_recent_transactions(
                session, today
            )
            return data

    # -- transaction stats --------------------------------------------------

    @staticmethod
    def _transactions_query(session, account_id):
        query = session.query(Transactions).filter(Transactions.acct == account_id)
        if hasattr(Transactions, "tombstone"):
            query = query.filter(Transactions.tombstone == 0)
        if hasattr(Transactions, "is_parent"):
            query = query.filter(Transactions.is_parent == 0)
        return query

    def _transaction_count(self, session, account_id) -> int:
        return (
            self._transactions_query(session, account_id)
            .with_entities(func.count(Transactions.id))
            .scalar()
            or 0
        )

    def _last_transaction_date(self, session, account_id) -> str | None:
        raw = (
            self._transactions_query(session, account_id)
            .with_entities(func.max(Transactions.date))
            .scalar()
        )
        if raw is None:
            return None
        try:
            return datetime.datetime.strptime(str(raw), "%Y%m%d").date().isoformat()
        except ValueError:
            return None

    def _fetch_recent_transactions(self, session, today) -> List[Transaction]:
        """Latest parent transactions across all accounts, newest first."""
        start = today - datetime.timedelta(days=RECENT_TRANSACTIONS_DAYS)
        rows = get_transactions(
            session, start_date=start, is_parent=True, include_deleted=False
        )[:RECENT_TRANSACTIONS_LIMIT]
        result = []
        for txn in rows:
            try:
                date_str = txn.get_date().isoformat()
            except (ValueError, TypeError):
                date_str = str(txn.date)
            result.append(
                Transaction(
                    date=date_str,
                    payee=txn.payee.name if txn.payee else None,
                    account=txn.account.name if txn.account else None,
                    amount=round((txn.amount or 0) / 100, 2),
                    category=txn.category.name if txn.category else None,
                    notes=txn.notes or None,
                    cleared=bool(txn.cleared),
                    pending=bool(txn.pending),
                    transfer=bool(txn.transferred_id),
                )
            )
        return result

    # -- sync actions -------------------------------------------------------

    async def run_bank_sync(self) -> None:
        """Trigger a bank sync on the Actual server and commit."""
        await self.hass.async_add_executor_job(self._run_bank_sync)

    def _run_bank_sync(self) -> None:
        with self._lock:
            self._ensure_session()
            self.actual.sync()
            self.actual.run_bank_sync(run_rules=True)
            self.actual.commit()

    async def run_budget_sync(self) -> None:
        """Pull latest budget file from the server."""
        await self.hass.async_add_executor_job(self._run_budget_sync)

    def _run_budget_sync(self) -> None:
        with self._lock:
            self._ensure_session()
            self.actual.sync()

    # -- connection test ----------------------------------------------------

    async def test_connection(self):
        return await self.hass.async_add_executor_job(self._test_connection_sync)

    def _test_connection_sync(self):
        try:
            with self._lock:
                session = self._ensure_session()
                if not session:
                    return "failed_file"
        except (
            SSLError,
            ConnectionError,
            AuthorizationError,
            UnknownFileId,
            InvalidFile,
            InvalidZipFile,
        ) as err:
            return classify_error(err)
        return None
