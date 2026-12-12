"""Standalone V5 model lifecycle governance ledger.

This module is deliberately disconnected from exchange/order APIs. It stores
candidate evaluation, paper probation and human live-authorisation decisions.
It cannot place orders. All permissions are bound to an exact model digest.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import hashlib
import json
import math
from pathlib import Path
import sqlite3
from typing import Any

VERSION = "NBOT_V5_GOVERNANCE_V1"
ORDER_AUTHORITY = "NONE"


class Stage(str, Enum):
    CREATED = "CREATED"
    OFFLINE_PASS = "OFFLINE_PASS"
    PAPER_PROBATION = "PAPER_PROBATION"
    PAPER_PASS = "PAPER_PASS"
    LIVE_AUTHORISED = "LIVE_AUTHORISED"
    LIVE_WARNING = "LIVE_WARNING"
    LIVE_SUSPENDED = "LIVE_SUSPENDED"
    REJECTED = "REJECTED"


@dataclass(frozen=True)
class Evaluation:
    model_id: str
    model_digest: str
    dataset_digest: str
    baseline_id: str
    trades: int
    independent_events: int
    net_r: float
    max_drawdown_r: float
    worst_trade_r: float
    cost_coverage: float
    unseen_data: bool
    leakage_checks_passed: bool


@dataclass(frozen=True)
class PaperResult:
    model_id: str
    model_digest: str
    period_start_ms: int
    period_end_ms: int
    trades: int
    independent_events: int
    net_r: float
    max_drawdown_r: float
    cost_coverage: float
    execution_parity_passed: bool


def _is_sha256(value: str) -> bool:
    """Return whether value is a lowercase, 64-character SHA-256 hex digest."""
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(character in "0123456789abcdef" for character in value)
    )


def _digest(payload: dict[str, Any]) -> tuple[str, str]:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return raw, hashlib.sha256(raw.encode()).hexdigest()


class GovernanceLedger:
    """Append-only state transitions; no connection to execution authority."""

    def __init__(self, path: str | Path = "data/observation/v5/governance.db"):
        self.path = Path(path)
        if self.path.resolve().parent.name.lower() != "v5":
            raise ValueError("V5_GOVERNANCE_LEDGER_MUST_LIVE_IN_V5_DIRECTORY")

    def _connect(self):
        conn = sqlite3.connect(str(self.path), timeout=30)
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=30000")
        return conn

    def initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS governance_events(
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    model_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    digest TEXT NOT NULL UNIQUE,
                    created_at_ms INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS governance_meta(
                    key TEXT PRIMARY KEY, value TEXT NOT NULL
                );
                CREATE UNIQUE INDEX IF NOT EXISTS governance_one_candidate
                ON governance_events(model_id) WHERE event_type='CANDIDATE_CREATED';
                CREATE UNIQUE INDEX IF NOT EXISTS governance_one_offline_pass
                ON governance_events(model_id) WHERE event_type='OFFLINE_EVALUATION_PASS';
                CREATE UNIQUE INDEX IF NOT EXISTS governance_one_paper_start
                ON governance_events(model_id) WHERE event_type='PAPER_PROBATION_STARTED';
                CREATE UNIQUE INDEX IF NOT EXISTS governance_one_paper_pass
                ON governance_events(model_id) WHERE event_type='PAPER_PROBATION_PASS';
                CREATE TRIGGER IF NOT EXISTS governance_no_update
                BEFORE UPDATE ON governance_events
                BEGIN SELECT RAISE(ABORT,'GOVERNANCE_EVENTS_APPEND_ONLY'); END;
                CREATE TRIGGER IF NOT EXISTS governance_no_delete
                BEFORE DELETE ON governance_events
                BEGIN SELECT RAISE(ABORT,'GOVERNANCE_EVENTS_APPEND_ONLY'); END;
            """)
            db.execute("INSERT OR IGNORE INTO governance_meta VALUES('version',?)", (VERSION,))
            db.execute("INSERT OR IGNORE INTO governance_meta VALUES('order_authority',?)",
                       (ORDER_AUTHORITY,))
            meta = dict(db.execute("SELECT key,value FROM governance_meta"))
            if meta.get("version") != VERSION or meta.get("order_authority") != "NONE":
                raise ValueError("GOVERNANCE_CONTRACT_MISMATCH")

    def _events(self, model_id: str) -> tuple[dict, ...]:
        with self._connect() as db:
            rows = db.execute(
                "SELECT event_type,payload,digest,created_at_ms FROM governance_events "
                "WHERE model_id=? ORDER BY seq", (model_id,)
            ).fetchall()
        events = []
        previous_time = 0
        for stored_type, raw, stored_digest, created_at_ms in rows:
            try:
                event = json.loads(raw)
                _, actual_digest = _digest(event)
            except (TypeError, ValueError, json.JSONDecodeError) as exc:
                raise ValueError("GOVERNANCE_EVENT_PAYLOAD_INVALID") from exc
            if (not isinstance(event, dict) or actual_digest != stored_digest or event.get("version") != VERSION
                    or event.get("event_type") != stored_type
                    or event.get("created_at_ms") != created_at_ms
                    or created_at_ms <= previous_time
                    or event.get("model_id") != model_id):
                raise ValueError("GOVERNANCE_EVENT_DIGEST_INVALID")
            events.append({**event, "digest": stored_digest})
            previous_time = created_at_ms
        return tuple(events)

    def _candidate(self, model_id: str) -> dict:
        events = self._events(model_id)
        if not events or events[0]["event_type"] != "CANDIDATE_CREATED":
            raise ValueError("GOVERNANCE_CANDIDATE_NOT_REGISTERED")
        if any(event["event_type"] == "CANDIDATE_CREATED" for event in events[1:]):
            raise ValueError("GOVERNANCE_CANDIDATE_ID_REUSED")
        return events[0]

    @staticmethod
    def _event_by_digest(events: tuple[dict, ...], digest: str, event_type: str):
        return next((event for event in events
                     if event["digest"] == digest and event["event_type"] == event_type), None)

    def _append(self, model_id: str, event_type: str, payload: dict, now_ms: int):
        if not model_id or type(now_ms) is not int or now_ms <= 0:
            raise ValueError("GOVERNANCE_EVENT_IDENTITY_INVALID")
        events = self._events(model_id)
        if events and now_ms <= events[-1]["created_at_ms"]:
            raise ValueError("GOVERNANCE_EVENT_TIME_NOT_INCREASING")
        body = {"version": VERSION, "model_id": model_id, "event_type": event_type,
                "created_at_ms": now_ms, "payload": payload}
        raw, digest = _digest(body)
        with self._connect() as db:
            db.execute("INSERT INTO governance_events(model_id,event_type,payload,digest,created_at_ms) "
                       "VALUES(?,?,?,?,?)", (model_id,event_type,raw,digest,now_ms))
        return digest

    def register_candidate(self, model_id: str, model_digest: str, training_digest: str,
                           feature_version: str, code_revision: str, now_ms: int):
        if (any(not isinstance(value, str) or not value for value in
                (model_id, feature_version, code_revision))
                or not _is_sha256(model_digest) or not _is_sha256(training_digest)
                or type(now_ms) is not int or now_ms <= 0):
            raise ValueError("CANDIDATE_PROVENANCE_REQUIRED")
        if self._events(model_id):
            raise ValueError("GOVERNANCE_CANDIDATE_ID_REUSED")
        return self._append(model_id, "CANDIDATE_CREATED", {
            "model_digest": model_digest, "training_digest": training_digest,
            "feature_version": feature_version, "code_revision": code_revision,
        }, now_ms)

    def record_offline_evaluation(self, result: Evaluation, now_ms: int,
                                  min_trades: int = 100, min_events: int = 30):
        if not isinstance(result, Evaluation):
            raise ValueError("OFFLINE_EVALUATION_RESULT_INVALID")
        if (type(min_trades) is not int or min_trades <= 0
                or type(min_events) is not int or min_events <= 0):
            raise ValueError("OFFLINE_EVALUATION_POLICY_INVALID")
        events = self._events(result.model_id)
        if not events or events[0]["event_type"] != "CANDIDATE_CREATED":
            raise ValueError("GOVERNANCE_CANDIDATE_NOT_REGISTERED")
        candidate = events[0]["payload"]
        if result.model_digest != candidate["model_digest"]:
            raise ValueError("OFFLINE_EVALUATION_MODEL_DIGEST_MISMATCH")
        if not _is_sha256(result.dataset_digest):
            raise ValueError("OFFLINE_EVALUATION_DATASET_DIGEST_INVALID")
        if result.dataset_digest == candidate["training_digest"]:
            raise ValueError("OFFLINE_EVALUATION_DATASET_NOT_UNSEEN")
        if any(event["event_type"] == "OFFLINE_EVALUATION_PASS" for event in events):
            raise ValueError("OFFLINE_EVALUATION_ALREADY_RECORDED")
        try:
            finite = all(
                not isinstance(value, bool) and isinstance(value, (int, float))
                and math.isfinite(float(value))
                for value in (result.net_r, result.max_drawdown_r,
                              result.worst_trade_r, result.cost_coverage)
            )
        except (TypeError, ValueError, OverflowError):
            finite = False
        if (type(result.trades) is not int or type(result.independent_events) is not int
                or not finite or not 0.0 <= result.cost_coverage <= 1.0
                or not result.dataset_digest or not result.baseline_id
                or type(result.unseen_data) is not bool
                or type(result.leakage_checks_passed) is not bool):
            raise ValueError("OFFLINE_EVALUATION_METRICS_INVALID")
        if (not result.unseen_data or not result.leakage_checks_passed
                or result.trades < min_trades or result.independent_events < min_events
                or result.cost_coverage < 1.0 or result.net_r <= 0
                or result.max_drawdown_r < 0 or result.worst_trade_r >= 0):
            raise ValueError("OFFLINE_EVALUATION_GATE_FAILED")
        return self._append(result.model_id, "OFFLINE_EVALUATION_PASS", {
            **result.__dict__, "gate_version": "V2",
        }, now_ms)

    def start_paper_probation(self, model_id: str, model_digest: str,
                              evaluation_digest: str, now_ms: int):
        events = self._events(model_id)
        if not events or events[0]["event_type"] != "CANDIDATE_CREATED":
            raise ValueError("GOVERNANCE_CANDIDATE_NOT_REGISTERED")
        if model_digest != events[0]["payload"]["model_digest"]:
            raise ValueError("PAPER_PROBATION_MODEL_DIGEST_MISMATCH")
        evaluation = self._event_by_digest(
            events, evaluation_digest, "OFFLINE_EVALUATION_PASS"
        )
        if evaluation is None:
            raise ValueError("OFFLINE_EVALUATION_EVIDENCE_REQUIRED")
        if any(event["event_type"] == "PAPER_PROBATION_STARTED" for event in events):
            raise ValueError("PAPER_PROBATION_ALREADY_STARTED")
        return self._append(model_id, "PAPER_PROBATION_STARTED", {
            "model_digest": model_digest, "evaluation_event_digest": evaluation_digest,
        }, now_ms)

    def record_paper_result(self, result: PaperResult, now_ms: int,
                            min_trades: int = 100, min_events: int = 30):
        if not isinstance(result, PaperResult):
            raise ValueError("PAPER_PROBATION_RESULT_INVALID")
        if (type(min_trades) is not int or min_trades <= 0
                or type(min_events) is not int or min_events <= 0
                or type(now_ms) is not int or now_ms <= 0):
            raise ValueError("PAPER_PROBATION_POLICY_OR_TIME_INVALID")
        events = self._events(result.model_id)
        if not events or events[0]["event_type"] != "CANDIDATE_CREATED":
            raise ValueError("GOVERNANCE_CANDIDATE_NOT_REGISTERED")
        if result.model_digest != events[0]["payload"]["model_digest"]:
            raise ValueError("PAPER_PROBATION_MODEL_DIGEST_MISMATCH")
        started = next((event for event in events
                        if event["event_type"] == "PAPER_PROBATION_STARTED"), None)
        if started is None:
            raise ValueError("PAPER_PROBATION_NOT_STARTED")
        if any(event["event_type"] == "PAPER_PROBATION_PASS" for event in events):
            raise ValueError("PAPER_PROBATION_ALREADY_RECORDED")
        try:
            finite = all(
                not isinstance(value, bool) and isinstance(value, (int, float))
                and math.isfinite(float(value))
                for value in (result.net_r, result.max_drawdown_r, result.cost_coverage)
            )
        except (TypeError, ValueError, OverflowError):
            finite = False
        if (type(result.period_start_ms) is not int or type(result.period_end_ms) is not int
                or result.period_start_ms < started["created_at_ms"]
                or result.period_end_ms <= result.period_start_ms
                or result.period_end_ms > now_ms
                or type(result.trades) is not int or type(result.independent_events) is not int
                or not finite or not 0.0 <= result.cost_coverage <= 1.0
                or result.max_drawdown_r < 0
                or type(result.execution_parity_passed) is not bool):
            raise ValueError("PAPER_PROBATION_METRICS_OR_PERIOD_INVALID")
        if (result.trades < min_trades or result.independent_events < min_events
                or result.cost_coverage < 1.0 or result.net_r <= 0
                or not result.execution_parity_passed):
            raise ValueError("PAPER_PROBATION_GATE_FAILED")
        return self._append(result.model_id, "PAPER_PROBATION_PASS", {
            **result.__dict__, "gate_version": "V2",
        }, now_ms)

    def authorise_live(self, model_id: str, model_digest: str, paper_event_digest: str,
                       operator_id: str, scope: str, risk_policy_digest: str,
                       expires_at_ms: int, now_ms: int, explicit_confirmation: bool):
        events = self._events(model_id)
        if not events or events[0]["event_type"] != "CANDIDATE_CREATED":
            raise ValueError("GOVERNANCE_CANDIDATE_NOT_REGISTERED")
        if model_digest != events[0]["payload"]["model_digest"]:
            raise ValueError("LIVE_APPROVAL_MODEL_DIGEST_MISMATCH")
        paper = self._event_by_digest(events, paper_event_digest, "PAPER_PROBATION_PASS")
        if paper is None or paper["payload"].get("model_digest") != model_digest:
            raise ValueError("PAPER_PROBATION_EVIDENCE_REQUIRED")
        if any(event["event_type"] == "LIVE_SUSPENDED" for event in events):
            raise ValueError("LIVE_SUSPENDED_CANDIDATE_CANNOT_REAUTHORISE")
        if (type(explicit_confirmation) is not bool or not explicit_confirmation
                or not all(isinstance(value, str) and value for value in (operator_id, scope))
                or not _is_sha256(risk_policy_digest)
                or type(expires_at_ms) is not int or type(now_ms) is not int
                or expires_at_ms <= now_ms):
            raise ValueError("EXPLICIT_SCOPED_UNEXPIRED_APPROVAL_REQUIRED")
        if self.current_live_authorisation(model_id, now_ms) is not None:
            raise ValueError("LIVE_AUTHORISATION_ALREADY_ACTIVE")
        return self._append(model_id, "LIVE_AUTHORISED", {
            "model_digest": model_digest, "paper_event_digest": paper_event_digest,
            "operator_id": operator_id, "scope": scope,
            "risk_policy_digest": risk_policy_digest, "expires_at_ms": expires_at_ms,
        }, now_ms)

    def record_live_health(self, model_id: str, model_digest: str, status: str,
                           metrics: dict, now_ms: int):
        if status not in {"HEALTHY", "WARNING", "SUSPENDED"} or not isinstance(metrics, dict):
            raise ValueError("LIVE_HEALTH_STATUS_INVALID")
        active = self.current_live_authorisation(model_id, now_ms)
        if active is None:
            raise ValueError("LIVE_HEALTH_REQUIRES_ACTIVE_AUTHORISATION")
        if model_digest != active.get("model_digest"):
            raise ValueError("LIVE_HEALTH_MODEL_DIGEST_MISMATCH")
        try:
            _digest(metrics)
        except (TypeError, ValueError) as exc:
            raise ValueError("LIVE_HEALTH_METRICS_INVALID") from exc
        return self._append(model_id, "LIVE_" + status, {
            "model_digest": model_digest, "metrics": metrics,
        }, now_ms)

    def current_live_authorisation(self, model_id: str, now_ms: int):
        if type(now_ms) is not int or now_ms < 0:
            raise ValueError("GOVERNANCE_CURRENT_TIME_INVALID")
        active = None
        for event in self._events(model_id):
            kind, payload = event["event_type"], event["payload"]
            if kind == "LIVE_AUTHORISED":
                active = payload
            elif active and payload.get("model_digest") == active.get("model_digest"):
                if kind == "LIVE_SUSPENDED":
                    active = None
                elif kind == "LIVE_WARNING":
                    active = {**active, "warning": True}
                elif kind == "LIVE_HEALTHY":
                    active = {**active, "warning": False}
        if active and active["expires_at_ms"] <= now_ms:
            return None
        return active

    def status(self):
        if not self.path.is_file():
            return {"version": VERSION, "events": 0, "order_authority": ORDER_AUTHORITY}
        with self._connect() as db:
            count = db.execute("SELECT COUNT(*) FROM governance_events").fetchone()[0]
        return {"version": VERSION, "events": count, "order_authority": ORDER_AUTHORITY}

    def submit_order(self, *_args, **_kwargs):
        raise RuntimeError("V5_GOVERNANCE_HAS_NO_ORDER_AUTHORITY")
