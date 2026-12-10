"""Isolated, append-only V5 research evidence foundation.

No import-time initialization, no V4 database access, no order authority,
no training or paper contest admission. All writes are opt-in via initialize().
"""
from __future__ import annotations

from dataclasses import asdict
import hashlib
import json
import math
from pathlib import Path
import sqlite3

from .v5_accounting import TradeAccounting, VERSION as ACCOUNTING_VERSION

VERSION = "NBOT_V5_EVIDENCE_V1"
ORDER_AUTHORITY = "NONE"
DEFAULT_LEDGER = Path("data/observation/v5/evidence.db")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS v5_metadata (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS v5_decisions (
    decision_id TEXT PRIMARY KEY,
    event_open_ms INTEGER NOT NULL,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL CHECK(side IN ('LONG','SHORT')),
    payload_json TEXT NOT NULL,
    digest TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS v5_entries (
    decision_id TEXT PRIMARY KEY,
    payload_json TEXT NOT NULL,
    digest TEXT NOT NULL,
    FOREIGN KEY(decision_id) REFERENCES v5_decisions(decision_id)
);
CREATE TABLE IF NOT EXISTS v5_outcomes (
    decision_id TEXT NOT NULL,
    exit_policy_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('SCORED','UNSCORABLE')),
    payload_json TEXT NOT NULL,
    digest TEXT NOT NULL,
    PRIMARY KEY(decision_id,exit_policy_id),
    FOREIGN KEY(decision_id) REFERENCES v5_decisions(decision_id)
);
CREATE TABLE IF NOT EXISTS v5_outcome_funding_links (
    decision_id TEXT PRIMARY KEY,
    capture_digest TEXT NOT NULL,
    proof_json TEXT NOT NULL,
    evidence_digest TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    digest TEXT NOT NULL,
    FOREIGN KEY(decision_id) REFERENCES v5_decisions(decision_id)
);
CREATE TRIGGER IF NOT EXISTS v5_outcome_funding_links_no_update
BEFORE UPDATE ON v5_outcome_funding_links BEGIN SELECT RAISE(ABORT,'IMMUTABLE_V5_FUNDING_LINK'); END;
CREATE TRIGGER IF NOT EXISTS v5_outcome_funding_links_no_delete
BEFORE DELETE ON v5_outcome_funding_links BEGIN SELECT RAISE(ABORT,'IMMUTABLE_V5_FUNDING_LINK'); END;
CREATE TRIGGER IF NOT EXISTS v5_decisions_no_update
BEFORE UPDATE ON v5_decisions BEGIN SELECT RAISE(ABORT,'IMMUTABLE_V5_DECISION'); END;
CREATE TRIGGER IF NOT EXISTS v5_decisions_no_delete
BEFORE DELETE ON v5_decisions BEGIN SELECT RAISE(ABORT,'IMMUTABLE_V5_DECISION'); END;
CREATE TRIGGER IF NOT EXISTS v5_entries_no_update
BEFORE UPDATE ON v5_entries BEGIN SELECT RAISE(ABORT,'IMMUTABLE_V5_ENTRY'); END;
CREATE TRIGGER IF NOT EXISTS v5_entries_no_delete
BEFORE DELETE ON v5_entries BEGIN SELECT RAISE(ABORT,'IMMUTABLE_V5_ENTRY'); END;
CREATE TRIGGER IF NOT EXISTS v5_outcomes_no_update
BEFORE UPDATE ON v5_outcomes BEGIN SELECT RAISE(ABORT,'IMMUTABLE_V5_OUTCOME'); END;
CREATE TRIGGER IF NOT EXISTS v5_outcomes_no_delete
BEFORE DELETE ON v5_outcomes BEGIN SELECT RAISE(ABORT,'IMMUTABLE_V5_OUTCOME'); END;
"""


def _encoded(payload: dict) -> tuple[str, str]:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return raw, hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _valid_digest(value: object) -> bool:
    return (isinstance(value, str) and len(value) == 64
            and all(char in "0123456789abcdef" for char in value.lower()))


class V5EvidenceStore:
    def __init__(self, path: str | Path = DEFAULT_LEDGER) -> None:
        self.path = Path(path)
        if self.path.resolve().parent.name.lower() != "v5":
            raise ValueError("V5_LEDGER_MUST_LIVE_IN_V5_DIRECTORY")

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=30)
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=30000")
        return conn

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(_SCHEMA)
            for key, value in (
                ("version", VERSION),
                ("accounting_version", ACCOUNTING_VERSION),
                ("order_authority", ORDER_AUTHORITY),
            ):
                conn.execute(
                    "INSERT OR IGNORE INTO v5_metadata(key,value) VALUES (?,?)",
                    (key, value),
                )
            stored = dict(conn.execute("SELECT key,value FROM v5_metadata"))
            if any(stored.get(k) != v for k, v in (
                ("version", VERSION),
                ("accounting_version", ACCOUNTING_VERSION),
                ("order_authority", ORDER_AUTHORITY),
            )):
                raise ValueError("V5_LEDGER_CONTRACT_MISMATCH")

    @staticmethod
    def _append(conn: sqlite3.Connection, *, table: str, key: tuple, columns: tuple,
                values: tuple, digest: str) -> None:
        if table not in {"v5_decisions", "v5_entries", "v5_outcomes", "v5_outcome_funding_links"}:
            raise ValueError("V5_TABLE_INVALID")
        column_sql = ",".join(columns)
        marks = ",".join("?" for _ in columns)
        conn.execute(
            f"INSERT OR IGNORE INTO {table} ({column_sql}) VALUES ({marks})", values
        )
        where = " AND ".join(f"{column}=?" for column in
                             (("decision_id", "exit_policy_id") if table == "v5_outcomes"
                              else ("decision_id",)))
        stored = conn.execute(
            f"SELECT digest FROM {table} WHERE {where}", key
        ).fetchone()
        if stored is None or stored[0] != digest:
            raise ValueError("V5_IMMUTABLE_ID_REUSED_WITH_DIFFERENT_PAYLOAD")

    def record_decision(
        self, *, decision_id: str, event_open_ms: int, symbol: str, side: str,
        setup_id: str, qualified: bool, reason: str, feature_digest: str,
        selection_policy_id: str,
    ) -> str:
        if (not all((decision_id, symbol, setup_id, reason, feature_digest,
                     selection_policy_id))
                or symbol != symbol.upper() or side not in ("LONG", "SHORT")
                or type(event_open_ms) is not int or event_open_ms < 0
                or event_open_ms % 300_000):
            raise ValueError("V5_DECISION_INVALID")
        if type(qualified) is not bool:
            raise ValueError("V5_DECISION_QUALIFICATION_INVALID")
        payload = {
            "v": VERSION, "decision_id": decision_id, "event_open_ms": event_open_ms,
            "symbol": symbol, "side": side, "setup_id": setup_id,
            "qualified": qualified, "reason": reason,
            "feature_digest": feature_digest,
            "selection_policy_id": selection_policy_id,
        }
        raw, digest = _encoded(payload)
        with self._connect() as conn:
            self._append(
                conn, table="v5_decisions", key=(decision_id,),
                columns=("decision_id","event_open_ms","symbol","side","payload_json","digest"),
                values=(decision_id,event_open_ms,symbol,side,raw,digest), digest=digest,
            )
        return digest

    def record_entry(
        self, *, entry, decision_digest: str, experience_decision_digest: str,
        instrument_digest: str,
        anchor_digest: str, market_refresh_digest: str,
        decision_as_of_ms: int, risk_budget_quote: float, risk_quote: float,
        admission_digest: str, admission_policy_id: str,
    ) -> None:
        from .v5_paired_exits import PairedEntry

        if (not isinstance(entry, PairedEntry)
                or not all(_valid_digest(x) for x in (
                    decision_digest, experience_decision_digest,
                    instrument_digest, anchor_digest,
                    market_refresh_digest, admission_digest))
                or not admission_policy_id
                or type(decision_as_of_ms) is not int
                or decision_as_of_ms > entry.entry_time_ms
                or isinstance(risk_budget_quote, bool)
                or isinstance(risk_quote, bool)
                or not isinstance(risk_budget_quote, (int, float))
                or not isinstance(risk_quote, (int, float))
                or not math.isfinite(float(risk_budget_quote))
                or not math.isfinite(float(risk_quote))
                or not (0 < float(risk_quote) <= float(risk_budget_quote))):
            raise ValueError("V5_ENTRY_EVIDENCE_INVALID")
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json,digest FROM v5_decisions WHERE decision_id=?",
                (entry.decision_id,),
            ).fetchone()
            if row is None:
                raise ValueError("V5_ENTRY_DECISION_NOT_RECORDED")
            decision = json.loads(row[0])
            if row[1] != decision_digest:
                raise ValueError("V5_ENTRY_DECISION_DIGEST_MISMATCH")
            if (decision.get("qualified") is not True
                    or decision.get("symbol") != entry.symbol
                    or decision.get("side") != entry.side):
                raise ValueError("V5_ENTRY_DECISION_NOT_QUALIFIED_OR_MISMATCHED")
            payload = {
                "v": VERSION, "decision_id": entry.decision_id,
                "decision_digest": decision_digest,
                "experience_decision_digest": experience_decision_digest,
                "entry": asdict(entry),
                "instrument_digest": instrument_digest,
                "anchor_digest": anchor_digest,
                "market_refresh_digest": market_refresh_digest,
                "decision_as_of_ms": decision_as_of_ms,
                "risk_budget_quote": float(risk_budget_quote),
                "risk_quote": float(risk_quote),
                "admission_digest": admission_digest,
                "admission_policy_id": admission_policy_id,
            }
            raw, digest = _encoded(payload)
            self._append(
                conn, table="v5_entries", key=(entry.decision_id,),
                columns=("decision_id", "payload_json", "digest"),
                values=(entry.decision_id, raw, digest), digest=digest,
            )

    def record_outcomes_batch(self, results) -> None:
        from .v5_paired_exits import ArmResult, EXIT_POLICIES

        if (not isinstance(results, tuple) or len(results) != len(EXIT_POLICIES)
                or {r.policy_id for r in results if isinstance(r, ArmResult)} != set(EXIT_POLICIES)
                or any(not isinstance(r, ArmResult) for r in results)
                or len({r.decision_id for r in results}) != 1
                or len({r.evidence_digest for r in results}) != 1
                or any(not _valid_digest(r.evidence_digest) for r in results)
                or any(r.status not in ("SCORED", "UNSCORABLE")
                       or (r.status == "SCORED") != (r.accounting is not None)
                       for r in results)):
            raise ValueError("V5_OUTCOME_BATCH_INVALID")
        with self._connect() as conn:
            for result in results:
                if result.accounting is None:
                    if not result.reason:
                        raise ValueError("V5_UNSCORABLE_REASON_REQUIRED")
                    status, accounting = "UNSCORABLE", None
                    reason = result.reason
                else:
                    if (not isinstance(result.accounting, TradeAccounting)
                            or result.reason == ""):
                        raise ValueError("V5_OUTCOME_INVALID")
                    if result.accounting.policy_version != ACCOUNTING_VERSION:
                        raise ValueError("V5_OUTCOME_ACCOUNTING_MISMATCH")
                    status, accounting, reason = "SCORED", asdict(result.accounting), None
                payload = {
                    "v": VERSION, "decision_id": result.decision_id,
                    "exit_policy_id": result.policy_id, "status": status,
                    "evidence_digest": result.evidence_digest,
                    "unscorable_reason": reason, "accounting": accounting,
                }
                raw, digest = _encoded(payload)
                self._append(
                    conn, table="v5_outcomes",
                    key=(result.decision_id, result.policy_id),
                    columns=("decision_id", "exit_policy_id", "status",
                             "payload_json", "digest"),
                    values=(result.decision_id, result.policy_id, status, raw, digest),
                    digest=digest,
                )

    def record_funding_capture_link(
        self, *, decision_id: str, capture_digest: str,
        proof: dict, evidence_digest: str,
    ) -> None:
        if (not decision_id or not _valid_digest(capture_digest)
                or not _valid_digest(evidence_digest) or not isinstance(proof, dict)):
            raise ValueError("V5_FUNDING_LINK_IDENTITY_INVALID")
        proof_raw, _ = _encoded(proof)
        payload = {
            "decision_id": decision_id, "capture_digest": capture_digest,
            "proof": proof, "evidence_digest": evidence_digest,
        }
        raw, digest = _encoded(payload)
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM v5_outcomes WHERE decision_id=?",
                (decision_id,),
            ).fetchall()
            try:
                stored_evidence_digests = {
                    json.loads(row[0]).get("evidence_digest") for row in rows
                }
            except (TypeError, ValueError, json.JSONDecodeError):
                stored_evidence_digests = set()
            if len(rows) != 3 or stored_evidence_digests != {evidence_digest}:
                raise ValueError("V5_FUNDING_LINK_OUTCOME_MISMATCH")
            self._append(
                conn, table="v5_outcome_funding_links", key=(decision_id,),
                columns=("decision_id","capture_digest","proof_json","evidence_digest",
                         "payload_json","digest"),
                values=(decision_id,capture_digest,proof_raw,evidence_digest,raw,digest),
                digest=digest,
            )

    def entry_count_for_event(self, event_open_ms: int) -> int:
        if not self.path.is_file():
            return 0
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM v5_entries e JOIN v5_decisions d "
                "ON e.decision_id=d.decision_id WHERE d.event_open_ms=?",
                (event_open_ms,),
            ).fetchone()
        return int(row[0])

    def has_symbol_entry_for_event(self, symbol: str, event_open_ms: int) -> bool:
        if not self.path.is_file():
            return False
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM v5_entries e JOIN v5_decisions d "
                "ON e.decision_id=d.decision_id "
                "WHERE d.symbol=? AND d.event_open_ms=? LIMIT 1",
                (symbol, event_open_ms),
            ).fetchone()
        return row is not None

    def has_entry(self, decision_id: str) -> bool:
        if not self.path.is_file():
            return False
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM v5_entries WHERE decision_id=?", (decision_id,)
            ).fetchone()
        return row is not None

    def unresolved_entry_statuses(self) -> tuple[dict, ...]:
        if not self.path.is_file():
            return ()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT e.decision_id,e.payload_json,e.digest,COUNT(o.exit_policy_id) "
                "FROM v5_entries e LEFT JOIN v5_outcomes o "
                "ON e.decision_id=o.decision_id GROUP BY e.decision_id "
                "HAVING COUNT(o.exit_policy_id) < 3 ORDER BY e.decision_id"
            ).fetchall()
        return tuple({
            "decision_id": row[0], "payload": json.loads(row[1]),
            "entry_digest": row[2], "outcome_count": row[3],
        } for row in rows)

    def entry_statuses(self) -> tuple[dict, ...]:
        if not self.path.is_file():
            return ()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT e.decision_id,e.payload_json,e.digest,COUNT(o.exit_policy_id) "
                "FROM v5_entries e LEFT JOIN v5_outcomes o "
                "ON e.decision_id=o.decision_id GROUP BY e.decision_id "
                "ORDER BY e.decision_id"
            ).fetchall()
        return tuple({
            "decision_id": row[0], "payload": json.loads(row[1]),
            "entry_digest": row[2], "outcome_count": row[3],
        } for row in rows)

    def record_outcome(
        self, *, decision_id: str, exit_policy_id: str,
        evidence_digest: str, result: TradeAccounting | None,
        unscorable_reason: str | None = None,
    ) -> None:
        if not all((decision_id, exit_policy_id, evidence_digest)):
            raise ValueError("V5_OUTCOME_IDENTITY_INVALID")
        if result is None:
            if not unscorable_reason:
                raise ValueError("V5_UNSCORABLE_REASON_REQUIRED")
            status, accounting = "UNSCORABLE", None
        else:
            if not isinstance(result, TradeAccounting) or unscorable_reason:
                raise ValueError("V5_OUTCOME_INVALID")
            if result.policy_version != ACCOUNTING_VERSION:
                raise ValueError("V5_OUTCOME_ACCOUNTING_MISMATCH")
            status, accounting = "SCORED", asdict(result)
        payload = {
            "v": VERSION, "decision_id": decision_id,
            "exit_policy_id": exit_policy_id, "status": status,
            "evidence_digest": evidence_digest,
            "unscorable_reason": unscorable_reason,
            "accounting": accounting,
        }
        raw, digest = _encoded(payload)
        with self._connect() as conn:
            self._append(
                conn, table="v5_outcomes",
                key=(decision_id,exit_policy_id),
                columns=("decision_id","exit_policy_id","status","payload_json","digest"),
                values=(decision_id,exit_policy_id,status,raw,digest), digest=digest,
            )

    def status(self) -> dict:
        if not self.path.is_file():
            return {"version": VERSION, "decisions": 0, "entries": 0,
                    "scored": 0, "unscorable": 0, "order_authority": ORDER_AUTHORITY}
        with self._connect() as conn:
            d = conn.execute("SELECT COUNT(*) FROM v5_decisions").fetchone()[0]
            entries = conn.execute("SELECT COUNT(*) FROM v5_entries").fetchone()[0]
            results = dict(conn.execute(
                "SELECT status,COUNT(*) FROM v5_outcomes GROUP BY status"
            ))
        return {
            "version": VERSION, "decisions": d, "entries": entries,
            "scored": results.get("SCORED",0),
            "unscorable": results.get("UNSCORABLE",0),
            "order_authority": ORDER_AUTHORITY,
        }

    def submit_order(self, *_args, **_kwargs):
        raise RuntimeError("V5_HAS_NO_ORDER_AUTHORITY")
