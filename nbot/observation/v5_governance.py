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

    def _append(self, model_id: str, event_type: str, payload: dict, now_ms: int):
        if not model_id or type(now_ms) is not int or now_ms <= 0:
            raise ValueError("GOVERNANCE_EVENT_IDENTITY_INVALID")
        body = {"version": VERSION, "model_id": model_id, "event_type": event_type,
                "created_at_ms": now_ms, "payload": payload}
        raw, digest = _digest(body)
        with self._connect() as db:
            db.execute("INSERT INTO governance_events(model_id,event_type,payload,digest,created_at_ms) "
                       "VALUES(?,?,?,?,?)", (model_id,event_type,raw,digest,now_ms))
        return digest

    def register_candidate(self, model_id: str, model_digest: str, training_digest: str,
                           feature_version: str, code_revision: str, now_ms: int):
        if not all((model_digest, training_digest, feature_version, code_revision)):
            raise ValueError("CANDIDATE_PROVENANCE_REQUIRED")
        return self._append(model_id, "CANDIDATE_CREATED", {
            "model_digest": model_digest, "training_digest": training_digest,
            "feature_version": feature_version, "code_revision": code_revision,
        }, now_ms)

    def record_offline_evaluation(self, result: Evaluation, now_ms: int,
                                  min_trades: int = 100, min_events: int = 30):
        if (not result.unseen_data or not result.leakage_checks_passed
                or result.trades < min_trades or result.independent_events < min_events
                or result.cost_coverage < 1.0 or result.net_r <= 0
                or result.max_drawdown_r < 0 or result.worst_trade_r >= 0):
            raise ValueError("OFFLINE_EVALUATION_GATE_FAILED")
        return self._append(result.model_id, "OFFLINE_EVALUATION_PASS", {
            **result.__dict__, "gate_version": "V1",
        }, now_ms)

    def start_paper_probation(self, model_id: str, model_digest: str,
                              evaluation_digest: str, now_ms: int):
        if not evaluation_digest:
            raise ValueError("OFFLINE_EVALUATION_EVIDENCE_REQUIRED")
        return self._append(model_id, "PAPER_PROBATION_STARTED", {
            "model_digest": model_digest, "evaluation_event_digest": evaluation_digest,
        }, now_ms)

    def record_paper_result(self, result: PaperResult, now_ms: int,
                            min_trades: int = 100, min_events: int = 30):
        if (result.period_end_ms <= result.period_start_ms or result.trades < min_trades
                or result.independent_events < min_events or result.cost_coverage < 1.0
                or result.net_r <= 0 or not result.execution_parity_passed):
            raise ValueError("PAPER_PROBATION_GATE_FAILED")
        return self._append(result.model_id, "PAPER_PROBATION_PASS", {
            **result.__dict__, "gate_version": "V1",
        }, now_ms)

    def authorise_live(self, model_id: str, model_digest: str, paper_event_digest: str,
                       operator_id: str, scope: str, risk_policy_digest: str,
                       expires_at_ms: int, now_ms: int, explicit_confirmation: bool):
        if (not explicit_confirmation or not all((model_digest, paper_event_digest,
                operator_id, scope, risk_policy_digest)) or expires_at_ms <= now_ms):
            raise ValueError("EXPLICIT_SCOPED_UNEXPIRED_APPROVAL_REQUIRED")
        return self._append(model_id, "LIVE_AUTHORISED", {
            "model_digest": model_digest, "paper_event_digest": paper_event_digest,
            "operator_id": operator_id, "scope": scope,
            "risk_policy_digest": risk_policy_digest, "expires_at_ms": expires_at_ms,
        }, now_ms)

    def record_live_health(self, model_id: str, model_digest: str, status: str,
                           metrics: dict, now_ms: int):
        if status not in {"HEALTHY", "WARNING", "SUSPENDED"}:
            raise ValueError("LIVE_HEALTH_STATUS_INVALID")
        return self._append(model_id, "LIVE_" + status, {
            "model_digest": model_digest, "metrics": metrics,
        }, now_ms)

    def current_live_authorisation(self, model_id: str, now_ms: int):
        with self._connect() as db:
            rows = db.execute(
                "SELECT payload FROM governance_events WHERE model_id=? "
                "AND event_type IN ('LIVE_AUTHORISED','LIVE_WARNING','LIVE_SUSPENDED') "
                "ORDER BY seq", (model_id,)).fetchall()
        active = None
        for (raw,) in rows:
            event = json.loads(raw)
            kind, payload = event["event_type"], event["payload"]
            if kind == "LIVE_AUTHORISED":
                active = payload
            elif active and payload.get("model_digest") == active.get("model_digest"):
                if kind == "LIVE_SUSPENDED":
                    active = None
                elif kind == "LIVE_WARNING":
                    active = {**active, "warning": True}
        if active and (active["expires_at_ms"] <= now_ms):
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
