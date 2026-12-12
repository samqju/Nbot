"""Canonical, I/O-free domain vocabulary and evidence envelope."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from types import MappingProxyType
from typing import Mapping

from .clock import as_utc


class DataStatus(StrEnum):
    COMPLETE = "COMPLETE"
    PARTIAL = "PARTIAL"
    STALE = "STALE"
    GAP = "GAP"
    INVALID = "INVALID"
    UNAVAILABLE = "UNAVAILABLE"


class DecisionStatus(StrEnum):
    SELECTED = "SELECTED"
    REJECTED = "REJECTED"
    UNSCORABLE = "UNSCORABLE"


class TradeStatus(StrEnum):
    OPEN = "OPEN"
    CLOSED = "CLOSED"
    UNRESOLVED = "UNRESOLVED"
    INVALID = "INVALID"


class OutcomeStatus(StrEnum):
    IMMATURE = "IMMATURE"
    MATURE = "MATURE"
    EXCLUDED = "EXCLUDED"


class EvaluationStatus(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    WAIT = "WAIT"


class AuthorityStatus(StrEnum):
    NONE = "NONE"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"
    APPROVED = "APPROVED"
    EXPIRED = "EXPIRED"
    REVOKED = "REVOKED"
    SUSPENDED = "SUSPENDED"


class Side(StrEnum):
    LONG = "LONG"
    SHORT = "SHORT"


class DomainError(ValueError):
    """Raised when a domain contract is invalid."""


def _freeze(value: object) -> object:
    if isinstance(value, Mapping):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(item) for item in value)
    return value


@dataclass(frozen=True, slots=True)
class RecordEnvelope:
    """Versioned immutable envelope for append-only evidence records."""

    record_id: str
    record_type: str
    schema_version: int
    occurred_at: datetime
    payload: Mapping[str, object]
    config_digest: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.record_id, str) or not self.record_id.strip():
        if not isinstance(self.record_id, str) or not self.record_id.strip():
            raise DomainError("record_id must be a non-empty string")
        if not isinstance(self.record_type, str) or not self.record_type.strip():
            raise DomainError("record_type must be a non-empty string")
        if type(self.schema_version) is not int or self.schema_version < 1:
            raise DomainError("schema_version must be a positive integer")
        if not isinstance(self.payload, Mapping):
            raise DomainError("payload must be a mapping")
        if self.config_digest is not None and (
            not isinstance(self.config_digest, str) or not self.config_digest.strip()
        ):
            raise DomainError("config_digest must be a non-empty string when supplied")
        object.__setattr__(self, "occurred_at", as_utc(self.occurred_at))
        object.__setattr__(self, "payload", _freeze(dict(self.payload)))
