"""V5 point-in-time label maturity proofs for verified virtual-trade evidence.

A proof is issued only after the exact immutable funding capture is verified,
its window covers the closed trade, and an explicit finality delay has elapsed.
The delay is a conservative research policy, not an exchange guarantee. This
module creates no labels and grants no order authority.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
import sqlite3

VERSION = "NBOT_V5_LABEL_MATURITY_V1"
POLICY_ID = "V5_FUNDING_CAPTURE_PLUS_24H_FINALITY_DELAY_V1"
FINALITY_DELAY_MS = 24 * 60 * 60 * 1000
ORDER_AUTHORITY = "NONE"
DEFAULT_LEDGER = Path("data/observation/v5/label_maturity.db")


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value: object) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _valid_digest(value: object) -> bool:
    return (isinstance(value, str) and len(value) == 64
            and all(ch in "0123456789abcdef" for ch in value))


@contextmanager
def _read_only(path: str | Path):
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    db = sqlite3.connect(uri, uri=True)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    try:
        yield db
    finally:
        db.close()


@dataclass(frozen=True)
class LabelMaturityProof:
    version: str
    policy_id: str
    decision_id: str
    symbol: str
    entry_time_ms: int
    exit_time_ms: int
    funding_capture_digest: str
    funding_proof_digest: str
    accounting_digest: str
    outcome_evidence_digest: str
    funding_captured_at_ms: int
    mature_at_ms: int
    recorded_at_ms: int
    clock_before_ms: int
    clock_after_ms: int
    clock_source_digest: str
    finality_delay_ms: int
    digest: str
    order_authority: str = ORDER_AUTHORITY


def build_label_maturity_proof(
    funding_path: str | Path,
    funding_capture_digest: str,
    *,
    symbol: str,
    entry_time_ms: int,
    exit_time_ms: int,
    accounting_digest: str,
    outcome_evidence_digest: str,
    decision_id: str,
    clock_client: object,
) -> LabelMaturityProof:
    """Verify an exact persisted funding capture and apply the frozen maturity rule.

    The capture must be complete, gap-free, for the same symbol, and cover the
    entire entry-to-exit interval. The 24-hour delay starts after the later of
    the trade exit and funding capture time. It does not claim Binance can never
    revise historical data; it is an explicit minimum research-finality policy.
    """
    if (not _valid_digest(funding_capture_digest)
            or not _valid_digest(accounting_digest)
            or not _valid_digest(outcome_evidence_digest)):
        raise ValueError("V5_MATURITY_SOURCE_DIGEST_INVALID")
    if (not isinstance(decision_id, str) or not decision_id.strip()
            or not isinstance(symbol, str) or not symbol or symbol != symbol.upper()
            or type(entry_time_ms) is not int or type(exit_time_ms) is not int
            or entry_time_ms < 0 or exit_time_ms <= entry_time_ms
            or not callable(getattr(clock_client, "server_time_ms", None))):
        raise ValueError("V5_MATURITY_TRADE_WINDOW_INVALID")
    if not Path(funding_path).is_file():
        raise ValueError("V5_MATURITY_FUNDING_LEDGER_MISSING")

    with _read_only(funding_path) as db:
        try:
            row = db.execute(
                "SELECT capture_digest,symbol,coverage_start_ms,coverage_end_ms,"
                "captured_at_ms,proof_json,payload_json "
                "FROM v5_funding_captures WHERE capture_digest=?",
                (funding_capture_digest,),
            ).fetchone()
            events = db.execute(
                "SELECT symbol,funding_time_ms,payload_json FROM v5_funding_events "
                "WHERE capture_digest=? ORDER BY funding_time_ms",
                (funding_capture_digest,),
            ).fetchall()
            metadata = dict(db.execute(
                "SELECT key,value FROM v5_funding_metadata"
            ).fetchall())
        except sqlite3.OperationalError as exc:
            raise ValueError("V5_MATURITY_FUNDING_LEDGER_SCHEMA_INVALID") from exc

    if (metadata.get("version") != "NBOT_V5_FUNDING_CAPTURE_V1"
            or metadata.get("order_authority") != ORDER_AUTHORITY
            or row is None):
        raise ValueError("V5_MATURITY_FUNDING_CAPTURE_NOT_FOUND_OR_INVALID")

    try:
        payload = json.loads(row["payload_json"])
        proof = json.loads(row["proof_json"])
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ValueError("V5_MATURITY_FUNDING_PAYLOAD_INVALID") from exc
    if (_digest(payload) != funding_capture_digest
            or payload.get("version") != "NBOT_V5_FUNDING_CAPTURE_V1"
            or payload.get("symbol") != symbol
            or row["symbol"] != symbol
            or payload.get("proof") != proof
            or proof.get("symbol") != symbol
            or proof.get("complete") is not True
            or proof.get("gaps") != []
            or proof.get("source_digest") is None
            or not _valid_digest(proof.get("source_digest"))
            or payload.get("captured_at_ms") != row["captured_at_ms"]
            or payload.get("coverage_start_ms") != row["coverage_start_ms"]
            or payload.get("coverage_end_ms") != row["coverage_end_ms"]
            or proof.get("coverage_start_ms") != row["coverage_start_ms"]
            or proof.get("coverage_end_ms") != row["coverage_end_ms"]):
        raise ValueError("V5_MATURITY_FUNDING_CAPTURE_PROOF_INVALID")
    if (row["coverage_start_ms"] > entry_time_ms
            or row["coverage_end_ms"] < exit_time_ms
            or row["captured_at_ms"] < exit_time_ms):
        raise ValueError("V5_MATURITY_FUNDING_WINDOW_INCOMPLETE")

    expected_events = payload.get("settlements")
    if not isinstance(expected_events, list):
        raise ValueError("V5_MATURITY_FUNDING_EVENTS_INVALID")
    stored_events = []
    for event in events:
        try:
            event_payload = json.loads(event["payload_json"])
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ValueError("V5_MATURITY_FUNDING_EVENT_PAYLOAD_INVALID") from exc
        if (event["symbol"] != symbol
                or event_payload.get("symbol") != symbol
                or event_payload.get("time_ms") != event["funding_time_ms"]):
            raise ValueError("V5_MATURITY_FUNDING_EVENT_LINEAGE_INVALID")
        stored_events.append(event_payload)
    if stored_events != expected_events:
        raise ValueError("V5_MATURITY_FUNDING_EVENT_COVERAGE_MISMATCH")

    try:
        clock_before_ms = clock_client.server_time_ms()
        clock_after_ms = clock_client.server_time_ms()
    except Exception as exc:
        raise ValueError("V5_MATURITY_SERVER_CLOCK_UNAVAILABLE") from exc
    if (type(clock_before_ms) is not int or type(clock_after_ms) is not int
            or clock_before_ms < 0 or clock_after_ms < clock_before_ms
            or clock_after_ms - clock_before_ms > 10_000):
        raise ValueError("V5_MATURITY_SERVER_CLOCK_INVALID")
    clock_source_digest = _digest({
        "source": "BINANCE_USDM_PUBLIC_SERVER_TIME",
        "before_ms": clock_before_ms, "after_ms": clock_after_ms,
    })
    funding_proof_digest = _digest(proof)
    mature_at = max(exit_time_ms, row["captured_at_ms"]) + FINALITY_DELAY_MS
    if clock_after_ms < mature_at:
        raise ValueError("V5_LABEL_NOT_MATURE")

    proof_payload = {
        "version": VERSION, "policy_id": POLICY_ID, "decision_id": decision_id, "symbol": symbol,
        "entry_time_ms": entry_time_ms, "exit_time_ms": exit_time_ms,
        "funding_capture_digest": funding_capture_digest,
        "funding_proof_digest": funding_proof_digest,
        "accounting_digest": accounting_digest,
        "outcome_evidence_digest": outcome_evidence_digest,
        "funding_captured_at_ms": row["captured_at_ms"],
        "mature_at_ms": mature_at, "recorded_at_ms": clock_after_ms,
        "clock_before_ms": clock_before_ms, "clock_after_ms": clock_after_ms,
        "clock_source_digest": clock_source_digest,
        "finality_delay_ms": FINALITY_DELAY_MS,
        "order_authority": ORDER_AUTHORITY,
    }
    return LabelMaturityProof(
        VERSION, POLICY_ID, decision_id, symbol, entry_time_ms, exit_time_ms,
        funding_capture_digest, funding_proof_digest, accounting_digest,
        outcome_evidence_digest, row["captured_at_ms"], mature_at, clock_after_ms,
        clock_before_ms, clock_after_ms, clock_source_digest,
        FINALITY_DELAY_MS, _digest(proof_payload),
    )


class V5LabelMaturityStore:
    """Append-only store for proofs bound to exact trade and source evidence."""

    def __init__(self, path: str | Path = DEFAULT_LEDGER):
        self.path = Path(path)
        if self.path.resolve().parent.name.lower() != "v5":
            raise ValueError("V5_MATURITY_LEDGER_MUST_LIVE_IN_V5_DIRECTORY")

    def _connect(self):
        db = sqlite3.connect(str(self.path), timeout=30)
        db.execute("PRAGMA busy_timeout=30000")
        return db

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS v5_maturity_metadata(
                    key TEXT PRIMARY KEY, value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS v5_label_maturity_proofs(
                    digest TEXT PRIMARY KEY, decision_id TEXT NOT NULL, symbol TEXT NOT NULL,
                    funding_capture_digest TEXT NOT NULL,
                    accounting_digest TEXT NOT NULL,
                    outcome_evidence_digest TEXT NOT NULL,
                    mature_at_ms INTEGER NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS v5_maturity_no_update
                BEFORE UPDATE ON v5_label_maturity_proofs
                BEGIN SELECT RAISE(ABORT,'IMMUTABLE_V5_LABEL_MATURITY'); END;
                CREATE TRIGGER IF NOT EXISTS v5_maturity_no_delete
                BEFORE DELETE ON v5_label_maturity_proofs
                BEGIN SELECT RAISE(ABORT,'IMMUTABLE_V5_LABEL_MATURITY'); END;
            """)
            for key, value in (("version", VERSION), ("order_authority", ORDER_AUTHORITY)):
                db.execute(
                    "INSERT OR IGNORE INTO v5_maturity_metadata(key,value) VALUES (?,?)",
                    (key, value),
                )
            metadata = dict(db.execute(
                "SELECT key,value FROM v5_maturity_metadata"
            ).fetchall())
            if metadata.get("version") != VERSION or metadata.get("order_authority") != ORDER_AUTHORITY:
                raise ValueError("V5_MATURITY_LEDGER_CONTRACT_MISMATCH")

    def append(self, proof: LabelMaturityProof) -> str:
        if (not isinstance(proof, LabelMaturityProof)
                or proof.version != VERSION or proof.policy_id != POLICY_ID
                or proof.order_authority != ORDER_AUTHORITY
                or proof.finality_delay_ms != FINALITY_DELAY_MS
                or not isinstance(proof.decision_id, str) or not proof.decision_id.strip()
                or not isinstance(proof.symbol, str) or not proof.symbol
                or proof.symbol != proof.symbol.upper()
                or type(proof.entry_time_ms) is not int or proof.entry_time_ms < 0
                or type(proof.exit_time_ms) is not int or proof.exit_time_ms <= proof.entry_time_ms
                or proof.mature_at_ms != max(proof.exit_time_ms, proof.funding_captured_at_ms) + FINALITY_DELAY_MS
                or proof.mature_at_ms > proof.recorded_at_ms
                or type(proof.clock_before_ms) is not int
                or type(proof.clock_after_ms) is not int
                or proof.clock_before_ms < 0
                or proof.clock_after_ms < proof.clock_before_ms
                or proof.clock_after_ms - proof.clock_before_ms > 10_000
                or proof.recorded_at_ms != proof.clock_after_ms
                or proof.clock_source_digest != _digest({
                    "source": "BINANCE_USDM_PUBLIC_SERVER_TIME",
                    "before_ms": proof.clock_before_ms,
                    "after_ms": proof.clock_after_ms,
                })
                or not _valid_digest(proof.clock_source_digest)
                or not all(_valid_digest(x) for x in (
                    proof.digest, proof.funding_capture_digest,
                    proof.funding_proof_digest, proof.accounting_digest,
                    proof.outcome_evidence_digest,
                ))):
            raise ValueError("V5_MATURITY_PROOF_INVALID")
        payload = asdict(proof)
        digest = payload.pop("digest")
        if _digest(payload) != digest:
            raise ValueError("V5_MATURITY_PROOF_DIGEST_INVALID")
        raw = _canonical(asdict(proof))
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "INSERT OR IGNORE INTO v5_label_maturity_proofs "
                "(digest,decision_id,symbol,funding_capture_digest,accounting_digest,"
                "outcome_evidence_digest,mature_at_ms,payload_json) VALUES (?,?,?,?,?,?,?,?)",
                (digest, proof.decision_id, proof.symbol, proof.funding_capture_digest,
                 proof.accounting_digest, proof.outcome_evidence_digest,
                 proof.mature_at_ms, raw),
            )
            saved = db.execute(
                "SELECT payload_json FROM v5_label_maturity_proofs WHERE digest=?",
                (digest,),
            ).fetchone()
            if saved is None or saved[0] != raw:
                raise ValueError("V5_MATURITY_PROOF_ID_REUSED")
        return digest

    def submit_order(self, *_args, **_kwargs):
        raise RuntimeError("V5_LABEL_MATURITY_HAS_NO_ORDER_AUTHORITY")
