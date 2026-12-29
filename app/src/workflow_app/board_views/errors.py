"""Typed errors and DB-failure guard for the board view/command layer."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterator


class BoardViewError(Exception):
    """Base error for the board view-model / command layer."""


class BoardAccessRefused(BoardViewError):
    """A non-human caller tried to use the human board surface."""


class BoardCommandRefused(BoardViewError, ValueError):
    """Domain refusal from a board command (preserves the exact reason)."""


class BoardNotFoundError(BoardViewError):
    """A referenced task, decision, agent, or artifact does not exist."""

    def __init__(self, message: str, *, resource: str | None = None,
                 identifier: Any = None) -> None:
        super().__init__(message)
        self.resource = resource
        self.identifier = identifier


class BoardDbUnavailableError(BoardViewError):
    """The central DB is unreachable; fail closed, nothing is recorded."""


class StaleSlotError(BoardCommandRefused):
    """A slot changed since the client loaded it (whole batch refused)."""

    def __init__(
        self,
        slot_ref: str,
        *,
        current_value: Any = None,
        updated_at: Any = None,
        message: str | None = None,
    ) -> None:
        self.slot_ref = slot_ref
        self.ref = slot_ref
        self.current_value = current_value
        self.updated_at = updated_at
        self.details = {
            "slot_ref": slot_ref,
            "current_value": current_value,
            "updated_at": updated_at,
        }
        super().__init__(
            message or (
                f"{slot_ref} changed since this screen loaded — "
                "re-read the current value and resubmit explicitly."
            )
        )


def _connection_error_types() -> tuple[type[BaseException], ...]:
    types: list[type[BaseException]] = [ConnectionError, TimeoutError]
    try:
        import psycopg

        for name in ("OperationalError", "InterfaceError"):
            cls = getattr(psycopg, name, None)
            if isinstance(cls, type) and issubclass(cls, BaseException):
                types.append(cls)
        errors_mod = getattr(psycopg, "errors", None)
        if errors_mod is not None:
            for name in (
                "OperationalError",
                "InterfaceError",
                "ConnectionException",
                "ConnectionFailure",
                "ConnectionTimeout",
                "AdminShutdown",
                "CrashShutdown",
                "CannotConnectNow",
            ):
                cls = getattr(errors_mod, name, None)
                if isinstance(cls, type) and issubclass(cls, BaseException):
                    types.append(cls)
    except Exception:  # noqa: BLE001 — psycopg is optional in pure tests
        pass
    return tuple(dict.fromkeys(types))


_DB_CONNECTION_ERRORS = _connection_error_types()


def is_db_connection_error(exc: BaseException) -> bool:
    """True only for connection-class failures, never domain errors."""
    return isinstance(exc, _DB_CONNECTION_ERRORS)


@contextmanager
def db_guard() -> Iterator[None]:
    """Map DB connection failures to BoardDbUnavailableError; re-raise rest."""
    try:
        yield
    except BoardViewError:
        raise
    except Exception as exc:  # noqa: BLE001 — classify, then re-raise
        if is_db_connection_error(exc):
            raise BoardDbUnavailableError(str(exc)) from exc
        raise
