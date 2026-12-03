"""DBAPI driver and SQLAlchemy dialect for Cloudflare Workers Analytics Engine."""

from datetime import date as Date
from datetime import datetime as Timestamp
from datetime import time as Time
from time import localtime

from sqlalchemy_cf_analytics_engine.dbapi import (
    INTEGER_TYPES,
    Connection,
    Cursor,
    apilevel,
    connect,
    paramstyle,
    threadsafety,
)
from sqlalchemy_cf_analytics_engine.exceptions import (
    DatabaseError,
    DataError,
    Error,
    IntegrityError,
    InterfaceError,
    InternalError,
    NotSupportedError,
    OperationalError,
    ProgrammingError,
    Warning,
)

Binary = bytes


def DateFromTicks(ticks: float) -> Date:
    """Construct a local date from epoch seconds."""
    return Date(*localtime(ticks)[:3])


def TimeFromTicks(ticks: float) -> Time:
    """Construct a local time from epoch seconds."""
    return Time(*localtime(ticks)[3:6])


def TimestampFromTicks(ticks: float) -> Timestamp:
    """Construct a local timestamp from epoch seconds."""
    return Timestamp.combine(DateFromTicks(ticks), TimeFromTicks(ticks))


class _TypeCategory:
    """Compare a DBAPI category with Cloudflare cursor description type codes."""

    def __init__(self, *codes: str) -> None:
        self.codes = codes

    def __eq__(self, other: object) -> bool:
        if isinstance(other, str):
            return other in self.codes
        return self is other


STRING = _TypeCategory("String")
NUMBER = _TypeCategory(*INTEGER_TYPES, "Float64")
DATETIME = _TypeCategory("DateTime")
BINARY = _TypeCategory()
ROWID = _TypeCategory()


__all__ = [
    "BINARY",
    "DATETIME",
    "NUMBER",
    "ROWID",
    "STRING",
    "Binary",
    "Connection",
    "Cursor",
    "DataError",
    "DatabaseError",
    "Date",
    "DateFromTicks",
    "Error",
    "IntegrityError",
    "InterfaceError",
    "InternalError",
    "NotSupportedError",
    "OperationalError",
    "ProgrammingError",
    "Time",
    "TimeFromTicks",
    "Timestamp",
    "TimestampFromTicks",
    "Warning",
    "apilevel",
    "connect",
    "paramstyle",
    "threadsafety",
]
