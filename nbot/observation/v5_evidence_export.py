"""Read-only audit of V5 decision-to-outcome evidence for model export.

This audit verifies decision context, virtual-entry, selected-outcome and (when
supplied) funding-capture lineage. It deliberately emits no training examples:
uniform all-decision counterfactual gross paths are now joined separately; independently
verified bid/ask costs, funding and point-in-time label maturity remain required before training.
"""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
import sqlite3
from typing import Iterable

VERSION = "NBOT_V5_EVIDENCE_EXPORT_AUDIT_V5"
ORDER_AUTHORITY = "NONE"
EXIT_POLICIES = ("FIXED_2R_V1", "TIME_EXIT_V1", "INTEGER_TRAIL_V1")


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value: object) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


@contextmanager
def _read_only(path: str | Path):
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        yield conn
    finally:
        conn.close()


@dataclass(frozen=True)
class ExportCoverageRow:
    decision_id: str
    event_open_ms: int
    symbol: str
    side: str
    decision_status: str
    export_status: str
    reason: str
    experience_decision_digest: str
    evidence_decision_digest: str | None
    entry_digest: str | None
    outcome_digest: str | None
    market_context_kind: str | None
    market_context_batch_digest: str | None
    market_context_record_digest: str | None
    funding_capture_digest: str | None
    exit_policy_id: str
    counterfactual_batch_digest: str | None = None
    counterfactual_candle_batch_digest: str | None = None
    counterfactual_outcome_digest: str | None = None
    counterfactual_status: str | None = None
    counterfactual_reason: str | None = None
    counterfactual_policy_batch_digest: str | None = None
    counterfactual_policy_plan_digest: str | None = None
    counterfactual_policy_outcome_digest: str | None = None
    counterfactual_policy_status: str | None = None
    counterfactual_policy_reason: str | None = None
    label_maturity_digest: str | None = None
    label_maturity_status: str = "NOT_PROVIDED"


@dataclass(frozen=True)
class ExportCoverageManifest:
    version: str
    exit_policy_id: str
    rows: tuple[ExportCoverageRow, ...]
    digest: str
    training_examples: tuple = ()
    order_authority: str = ORDER_AUTHORITY

    @property
    def counts(self) -> dict[str, int]:
        result: dict[str, int] = {}
        for row in self.rows:
            result[row.export_status] = result.get(row.export_status, 0) + 1
        return dict(sorted(result.items()))


def _experience_decision_valid(payload: dict, stored_digest: str) -> bool:
    fields = (
        "decision_id", "event_open_ms", "symbol", "side", "status", "reason",
        "setup", "regime", "feature_digest", "cost_r_estimate",
        "initial_stop_price", "selection_policy_id", "universe_digest",
        "candle_batch_digest",
    )
    return (
        all(key in payload for key in fields)
        and _digest({key: payload[key] for key in fields}) == stored_digest
    )


def _payload_digest_valid(raw: str, stored_digest: str) -> dict | None:
    try:
        payload = json.loads(raw)
        if not isinstance(payload, dict) or _digest(payload) != stored_digest:
            return None
        return payload
    except (TypeError, ValueError, json.JSONDecodeError):
        return None


def _load_counterfactual_outcomes(path: str | Path | None) -> dict[tuple[str, str], dict]:
    """Read and verify immutable shadow-outcome rows, keyed by source batch/decision."""
    if path is None:
        return {}
    with _read_only(path) as db:
        try:
            batches = db.execute(
                "SELECT digest,simulator_version,policy_id,decision_batch_digest,"
                "candle_batch_digest,decision_as_of_ms,row_count,payload_json "
                "FROM v5_cf_outcome_batches"
            ).fetchall()
            outcomes = db.execute(
                "SELECT batch_digest,decision_id,symbol,side,decision_status,status,reason,"
                "decision_digest,context_kind,context_batch_digest,context_record_digest,"
                "context_link_digest,candle_coverage_digest,payload_json,digest "
                "FROM v5_cf_outcomes ORDER BY batch_digest,decision_id"
            ).fetchall()
        except sqlite3.OperationalError as exc:
            raise ValueError("V5_EXPORT_COUNTERFACTUAL_LEDGER_SCHEMA_INVALID") from exc

    by_batch = {}
    for batch in batches:
        payload = _payload_digest_valid(batch["payload_json"], batch["digest"])
        if (payload is None
                or payload.get("version") != "NBOT_V5_COUNTERFACTUAL_OUTCOMES_V1"
                or payload.get("order_authority") != ORDER_AUTHORITY
                or payload.get("simulator_version") != batch["simulator_version"]
                or payload.get("policy_id") != batch["policy_id"]
                or payload.get("decision_batch_digest") != batch["decision_batch_digest"]
                or payload.get("candle_batch_digest") != batch["candle_batch_digest"]
                or payload.get("decision_as_of_ms") != batch["decision_as_of_ms"]
                or payload.get("row_count") != batch["row_count"]):
            raise ValueError("V5_EXPORT_COUNTERFACTUAL_BATCH_DIGEST_INVALID")
        by_batch[batch["digest"]] = {
            "payload": payload, "rows": [], "count": 0,
        }

    result = {}
    for row in outcomes:
        batch = by_batch.get(row["batch_digest"])
        if batch is None:
            raise ValueError("V5_EXPORT_COUNTERFACTUAL_ORPHAN_OUTCOME")
        try:
            outcome = json.loads(row["payload_json"])
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ValueError("V5_EXPORT_COUNTERFACTUAL_OUTCOME_JSON_INVALID") from exc
        batch_payload = batch["payload"]
        expected_digest = _digest({
            "simulation_digest": batch_payload.get("simulation_digest"),
            "decision_batch_digest": batch_payload.get("decision_batch_digest"),
            "candle_batch_digest": batch_payload.get("candle_batch_digest"),
            "decision_context_link_digest": row["context_link_digest"],
            "result": outcome,
        })
        if (not isinstance(outcome, dict) or expected_digest != row["digest"]
                or outcome.get("decision_id") != row["decision_id"]
                or outcome.get("symbol") != row["symbol"]
                or outcome.get("side") != row["side"]
                or outcome.get("decision_status") != row["decision_status"]
                or outcome.get("status") != row["status"]
                or outcome.get("reason") != row["reason"]
                or outcome.get("decision_digest") != row["decision_digest"]
                or (row["decision_status"] != "QUALIFIED"
                    and row["status"] != "NOT_SELECTED_NO_ENTRY")
                or (row["decision_status"] == "QUALIFIED"
                    and row["status"] == "NOT_SELECTED_NO_ENTRY")
                or not isinstance(row["context_link_digest"], str)
                or len(row["context_link_digest"]) != 64
                or outcome.get("candle_coverage_digest") != row["candle_coverage_digest"]):
            raise ValueError("V5_EXPORT_COUNTERFACTUAL_OUTCOME_LINEAGE_INVALID")
        batch["count"] += 1
        key = (batch_payload["decision_batch_digest"], row["decision_id"])
        if key in result:
            raise ValueError("V5_EXPORT_COUNTERFACTUAL_OUTCOME_AMBIGUOUS")
        result[key] = {
            "batch_digest": row["batch_digest"],
            "candle_batch_digest": batch_payload["candle_batch_digest"],
            "outcome_digest": row["digest"],
            "context_kind": row["context_kind"],
            "context_batch_digest": row["context_batch_digest"],
            "context_record_digest": row["context_record_digest"],
            "context_link_digest": row["context_link_digest"],
            "decision_digest": row["decision_digest"],
            "symbol": row["symbol"], "side": row["side"],
            "decision_status": row["decision_status"],
            "status": row["status"], "reason": row["reason"],
        }
    for batch in by_batch.values():
        if batch["count"] != batch["payload"]["row_count"]:
            raise ValueError("V5_EXPORT_COUNTERFACTUAL_ROW_COVERAGE_INVALID")
    return result



def _load_counterfactual_policy_outcomes(
    path: str | Path | None,
) -> dict[tuple[str, str], dict]:
    """Verify uniform all-decision gross paths from their separate immutable ledger."""
    if path is None:
        return {}
    with _read_only(path) as db:
        try:
            batches = db.execute(
                "SELECT digest,version,policy_id,decision_batch_digest,"
                "decision_candle_batch_digest,future_candle_batch_digest,"
                "plan_batch_digest,decision_as_of_ms,row_count,payload_json "
                "FROM v5_cf_policy_batches"
            ).fetchall()
            outcomes = db.execute(
                "SELECT batch_digest,decision_id,symbol,side,decision_status,"
                "plan_status,status,reason,decision_digest,plan_digest,"
                "context_link_digest,payload_json,digest "
                "FROM v5_cf_policy_outcomes ORDER BY batch_digest,decision_id"
            ).fetchall()
        except sqlite3.OperationalError as exc:
            raise ValueError("V5_EXPORT_COUNTERFACTUAL_POLICY_LEDGER_SCHEMA_INVALID") from exc

    by_batch = {}
    for batch in batches:
        payload = _payload_digest_valid(batch["payload_json"], batch["digest"])
        if (payload is None
                or payload.get("version") != "NBOT_V5_COUNTERFACTUAL_POLICY_OUTCOMES_V1"
                or payload.get("simulation_version") != batch["version"]
                or payload.get("policy_id") != batch["policy_id"]
                or payload.get("decision_batch_digest") != batch["decision_batch_digest"]
                or payload.get("decision_candle_batch_digest") != batch["decision_candle_batch_digest"]
                or payload.get("future_candle_batch_digest") != batch["future_candle_batch_digest"]
                or payload.get("plan_batch_digest") != batch["plan_batch_digest"]
                or payload.get("decision_as_of_ms") != batch["decision_as_of_ms"]
                or payload.get("row_count") != batch["row_count"]
                or payload.get("order_authority") != ORDER_AUTHORITY):
            raise ValueError("V5_EXPORT_COUNTERFACTUAL_POLICY_BATCH_DIGEST_INVALID")
        by_batch[batch["digest"]] = {"payload": payload, "count": 0}

    result = {}
    for row in outcomes:
        batch = by_batch.get(row["batch_digest"])
        if batch is None:
            raise ValueError("V5_EXPORT_COUNTERFACTUAL_POLICY_ORPHAN_OUTCOME")
        try:
            outcome = json.loads(row["payload_json"])
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ValueError("V5_EXPORT_COUNTERFACTUAL_POLICY_OUTCOME_JSON_INVALID") from exc
        expected_digest = _digest({
            "batch_digest": row["batch_digest"],
            "context_link_digest": row["context_link_digest"],
            "result": outcome,
        })
        if (not isinstance(outcome, dict) or expected_digest != row["digest"]
                or outcome.get("decision_id") != row["decision_id"]
                or outcome.get("symbol") != row["symbol"]
                or outcome.get("side") != row["side"]
                or outcome.get("decision_status") != row["decision_status"]
                or outcome.get("plan_status") != row["plan_status"]
                or outcome.get("status") != row["status"]
                or outcome.get("reason") != row["reason"]
                or outcome.get("decision_digest") != row["decision_digest"]
                or outcome.get("plan_digest") != row["plan_digest"]
                or not isinstance(row["context_link_digest"], str)
                or len(row["context_link_digest"]) != 64
                or any(ch not in "0123456789abcdef" for ch in row["context_link_digest"])):
            raise ValueError("V5_EXPORT_COUNTERFACTUAL_POLICY_OUTCOME_LINEAGE_INVALID")
        batch["count"] += 1
        key = (batch["payload"]["decision_batch_digest"], row["decision_id"])
        if key in result:
            raise ValueError("V5_EXPORT_COUNTERFACTUAL_POLICY_OUTCOME_AMBIGUOUS")
        result[key] = {
            "batch_digest": row["batch_digest"],
            "decision_candle_batch_digest": batch["payload"]["decision_candle_batch_digest"],
            "future_candle_batch_digest": batch["payload"]["future_candle_batch_digest"],
            "outcome_digest": row["digest"],
            "context_link_digest": row["context_link_digest"],
            "decision_digest": row["decision_digest"],
            "plan_digest": row["plan_digest"],
            "symbol": row["symbol"], "side": row["side"],
            "decision_status": row["decision_status"],
            "plan_status": row["plan_status"],
            "status": row["status"], "reason": row["reason"],
        }
    for batch in by_batch.values():
        if batch["count"] != batch["payload"]["row_count"]:
            raise ValueError("V5_EXPORT_COUNTERFACTUAL_POLICY_ROW_COVERAGE_INVALID")
    return result



def _load_label_maturity_proofs(path: str | Path | None) -> dict[str, dict]:
    """Read exact decision-bound maturity proofs from their separate immutable ledger."""
    if path is None:
        return {}
    with _read_only(path) as db:
        try:
            metadata = dict(db.execute(
                "SELECT key,value FROM v5_maturity_metadata"
            ).fetchall())
            rows = db.execute(
                "SELECT digest,decision_id,symbol,funding_capture_digest,"
                "accounting_digest,outcome_evidence_digest,mature_at_ms,payload_json "
                "FROM v5_label_maturity_proofs ORDER BY decision_id"
            ).fetchall()
        except sqlite3.OperationalError as exc:
            raise ValueError("V5_EXPORT_LABEL_MATURITY_LEDGER_SCHEMA_INVALID") from exc
    if (metadata.get("version") != "NBOT_V5_LABEL_MATURITY_V1"
            or metadata.get("order_authority") != ORDER_AUTHORITY):
        raise ValueError("V5_EXPORT_LABEL_MATURITY_LEDGER_CONTRACT_INVALID")

    result = {}
    for row in rows:
        try:
            payload = json.loads(row["payload_json"])
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ValueError("V5_EXPORT_LABEL_MATURITY_PAYLOAD_INVALID") from exc
        digest_payload = dict(payload) if isinstance(payload, dict) else {}
        digest_payload.pop("digest", None)
        clock_digest = _digest({
            "source": "BINANCE_USDM_PUBLIC_SERVER_TIME",
            "before_ms": payload.get("clock_before_ms"),
            "after_ms": payload.get("clock_after_ms"),
        }) if isinstance(payload, dict) else None
        if (not isinstance(payload, dict)
                or _digest(digest_payload) != row["digest"]
                or payload.get("digest") != row["digest"]
                or payload.get("version") != "NBOT_V5_LABEL_MATURITY_V1"
                or payload.get("policy_id") != "V5_FUNDING_CAPTURE_PLUS_24H_FINALITY_DELAY_V1"
                or payload.get("order_authority") != ORDER_AUTHORITY
                or payload.get("decision_id") != row["decision_id"]
                or payload.get("symbol") != row["symbol"]
                or payload.get("funding_capture_digest") != row["funding_capture_digest"]
                or payload.get("accounting_digest") != row["accounting_digest"]
                or payload.get("outcome_evidence_digest") != row["outcome_evidence_digest"]
                or payload.get("mature_at_ms") != row["mature_at_ms"]
                or payload.get("finality_delay_ms") != 86_400_000
                or type(payload.get("entry_time_ms")) is not int
                or type(payload.get("exit_time_ms")) is not int
                or payload.get("exit_time_ms") <= payload.get("entry_time_ms")
                or type(payload.get("clock_before_ms")) is not int
                or type(payload.get("clock_after_ms")) is not int
                or payload.get("clock_after_ms") < payload.get("clock_before_ms")
                or payload.get("clock_after_ms") - payload.get("clock_before_ms") > 10_000
                or payload.get("recorded_at_ms") != payload.get("clock_after_ms")
                or payload.get("recorded_at_ms") < payload.get("mature_at_ms")
                or payload.get("clock_source_digest") != clock_digest
                or not isinstance(payload.get("funding_proof_digest"), str)
                or len(payload.get("funding_proof_digest", "")) != 64
                or any(ch not in "0123456789abcdef" for ch in payload.get("funding_proof_digest", ""))):
            raise ValueError("V5_EXPORT_LABEL_MATURITY_PROOF_INVALID")
        if row["decision_id"] in result:
            raise ValueError("V5_EXPORT_LABEL_MATURITY_DUPLICATE_DECISION")
        result[row["decision_id"]] = payload
    return result


def audit_v5_evidence_export(
    experience_path: str | Path,
    evidence_path: str | Path,
    *,
    funding_path: str | Path | None = None,
    counterfactual_path: str | Path | None = None,
    counterfactual_policy_path: str | Path | None = None,
    label_maturity_path: str | Path | None = None,
    exit_policy_id: str = "FIXED_2R_V1",
) -> ExportCoverageManifest:
    """Audit every persisted experience decision; never silently drop a row.

    This is a coverage/audit stage, not a feature exporter. It emits no training
    examples until point-in-time feature reconstruction, funding lineage and
    label-maturity evidence can all be independently verified.
    """
    if exit_policy_id not in EXIT_POLICIES:
        raise ValueError("V5_EXPORT_EXIT_POLICY_UNKNOWN")
    with ExitStack() as stack:
        exp = stack.enter_context(_read_only(experience_path))
        ev = stack.enter_context(_read_only(evidence_path))
        funding = stack.enter_context(_read_only(funding_path)) if funding_path is not None else None
        exp_rows = exp.execute(
            "SELECT batch_digest,decision_id,symbol,side,status,digest,payload_json "
            "FROM decision_records ORDER BY decision_id"
        ).fetchall()
        evidence_decisions = {
            row["decision_id"]: row
            for row in ev.execute(
                "SELECT decision_id,payload_json,digest FROM v5_decisions"
            ).fetchall()
        }
        entries = {
            row["decision_id"]: row
            for row in ev.execute(
                "SELECT decision_id,payload_json,digest FROM v5_entries"
            ).fetchall()
        }
        outcomes = {
            row["decision_id"]: row
            for row in ev.execute(
                "SELECT decision_id,status,payload_json,digest FROM v5_outcomes "
                "WHERE exit_policy_id=?", (exit_policy_id,)
            ).fetchall()
        }
        try:
            funding_links = {
                row["decision_id"]: row
                for row in ev.execute(
                    "SELECT decision_id,capture_digest,proof_json,evidence_digest,"
                    "payload_json,digest FROM v5_outcome_funding_links"
                ).fetchall()
            }
        except sqlite3.OperationalError:
            funding_links = {}
        funding_captures = {}
        if funding is not None:
            try:
                funding_captures = {
                    row["capture_digest"]: row
                    for row in funding.execute(
                        "SELECT capture_digest,symbol,coverage_start_ms,coverage_end_ms,"
                        "captured_at_ms,proof_json,payload_json FROM v5_funding_captures"
                    ).fetchall()
                }
            except sqlite3.OperationalError:
                funding_captures = {}

        try:
            context_links = {
                row["decision_id"]: row
                for row in exp.execute(
                    "SELECT decision_id,context_kind,context_batch_digest,"
                    "context_record_digest,digest,payload_json FROM decision_context_links"
                ).fetchall()
            }
        except sqlite3.OperationalError:
            context_links = {}

    counterfactual_rows = _load_counterfactual_outcomes(counterfactual_path)
    counterfactual_policy_rows = _load_counterfactual_policy_outcomes(counterfactual_policy_path)
    label_maturity_rows = _load_label_maturity_proofs(label_maturity_path)
    used_maturity: set[str] = set()
    result: list[ExportCoverageRow] = []
    seen: set[str] = set()
    for row in exp_rows:
        decision_id = row["decision_id"]
        if decision_id in seen:
            raise ValueError("V5_EXPORT_DUPLICATE_EXPERIENCE_DECISION")
        seen.add(decision_id)
        try:
            exp_payload = json.loads(row["payload_json"])
        except (TypeError, ValueError, json.JSONDecodeError):
            exp_payload = {}
        if not _experience_decision_valid(exp_payload, row["digest"]):
            raise ValueError("V5_EXPORT_EXPERIENCE_DECISION_DIGEST_INVALID")
        if (exp_payload.get("decision_id") != decision_id
                or exp_payload.get("symbol") != row["symbol"]
                or exp_payload.get("side") != row["side"]
                or exp_payload.get("status") != row["status"]):
            raise ValueError("V5_EXPORT_EXPERIENCE_DECISION_ROW_MISMATCH")

        ev_dec = evidence_decisions.get(decision_id)
        entry = entries.get(decision_id)
        outcome = outcomes.get(decision_id)
        ev_digest = entry_digest = outcome_digest = None
        context_kind = context_batch_digest = context_record_digest = None
        funding_capture_digest = None
        maturity_payload = label_maturity_rows.get(decision_id)
        maturity_digest = maturity_payload.get("digest") if maturity_payload is not None else None
        maturity_status = "NOT_PROVIDED"
        funding_link = funding_links.get(decision_id)
        context_link = context_links.get(decision_id)
        counterfactual = counterfactual_rows.get((row["batch_digest"], decision_id))
        counterfactual_policy = counterfactual_policy_rows.get((row["batch_digest"], decision_id))
        if counterfactual is not None:
            if (counterfactual["decision_digest"] != row["digest"]
                    or counterfactual["symbol"] != row["symbol"]
                    or counterfactual["side"] != row["side"]
                    or counterfactual["decision_status"] != row["status"]
                    or context_link is None
                    or counterfactual["context_link_digest"] != context_link["digest"]
                    or counterfactual["context_kind"] != context_link["context_kind"]
                    or counterfactual["context_batch_digest"] != context_link["context_batch_digest"]
                    or counterfactual["context_record_digest"] != context_link["context_record_digest"]):
                raise ValueError("V5_EXPORT_COUNTERFACTUAL_DECISION_CONTEXT_MISMATCH")
        if counterfactual_policy is not None:
            if (counterfactual_policy["decision_digest"] != row["digest"]
                    or counterfactual_policy["symbol"] != row["symbol"]
                    or counterfactual_policy["side"] != row["side"]
                    or counterfactual_policy["decision_status"] != row["status"]
                    or context_link is None
                    or counterfactual_policy["context_link_digest"] != context_link["digest"]):
                raise ValueError("V5_EXPORT_COUNTERFACTUAL_POLICY_DECISION_CONTEXT_MISMATCH")
        if funding_link is not None:
            link_payload = _payload_digest_valid(
                funding_link["payload_json"], funding_link["digest"]
            )
            proof_payload = _payload_digest_valid(
                funding_link["proof_json"], _digest(json.loads(funding_link["proof_json"]))
            )
            if (link_payload is None or proof_payload is None
                    or link_payload.get("decision_id") != decision_id
                    or link_payload.get("capture_digest") != funding_link["capture_digest"]
                    or link_payload.get("proof") != proof_payload
                    or json.loads(funding_link["proof_json"]) != proof_payload
                    or link_payload.get("evidence_digest") != funding_link["evidence_digest"]):
                raise ValueError("V5_EXPORT_FUNDING_LINK_DIGEST_INVALID")
            funding_capture_digest = funding_link["capture_digest"]
            if funding is not None:
                capture_row = funding_captures.get(funding_capture_digest)
                if capture_row is None:
                    raise ValueError("V5_EXPORT_FUNDING_CAPTURE_NOT_FOUND")
                capture_payload = _payload_digest_valid(
                    capture_row["payload_json"], funding_capture_digest
                )
                if (capture_payload is None
                        or capture_payload.get("symbol") != row["symbol"]
                        or capture_payload.get("proof") != proof_payload
                        or json.loads(capture_row["proof_json"]) != proof_payload
                        or capture_row["symbol"] != row["symbol"]
                        or capture_row["coverage_start_ms"] != proof_payload.get("coverage_start_ms")
                        or capture_row["coverage_end_ms"] != proof_payload.get("coverage_end_ms")
                        or proof_payload.get("source_digest") is None
                        or proof_payload.get("symbol") != row["symbol"]):
                    raise ValueError("V5_EXPORT_FUNDING_CAPTURE_LINEAGE_MISMATCH")
        if context_link is not None:
            context_payload = _payload_digest_valid(
                context_link["payload_json"], context_link["digest"]
            )
            if (context_payload is None
                    or context_payload.get("decision_id") != decision_id
                    or context_payload.get("decision_batch_digest") != row["batch_digest"]
                    or context_payload.get("decision_digest") != row["digest"]
                    or context_payload.get("symbol") != row["symbol"]
                    or context_payload.get("side") != row["side"]
                    or context_payload.get("context_kind") != context_link["context_kind"]
                    or context_payload.get("context_batch_digest") != context_link["context_batch_digest"]
                    or context_payload.get("context_record_digest") != context_link["context_record_digest"]):
                raise ValueError("V5_EXPORT_MARKET_CONTEXT_LINK_INVALID")
            context_kind = context_link["context_kind"]
            context_batch_digest = context_link["context_batch_digest"]
            context_record_digest = context_link["context_record_digest"]
            if context_kind == "SHORTLIST_REFRESH":
                source_context = exp.execute(
                    "SELECT digest FROM market_refresh_records "
                    "WHERE batch_digest=? AND symbol=?",
                    (context_batch_digest, row["symbol"]),
                ).fetchone()
                if source_context is None or source_context["digest"] != context_record_digest:
                    raise ValueError("V5_EXPORT_SHORTLIST_CONTEXT_SOURCE_MISMATCH")
            elif context_kind == "UNIVERSE_SNAPSHOT":
                if (context_batch_digest != exp_payload.get("universe_digest")
                        or not isinstance(context_record_digest, str)
                        or len(context_record_digest) != 64
                        or any(ch not in "0123456789abcdef" for ch in context_record_digest)):
                    raise ValueError("V5_EXPORT_UNIVERSE_CONTEXT_REFERENCE_INVALID")
            else:
                raise ValueError("V5_EXPORT_MARKET_CONTEXT_KIND_INVALID")
        status, reason = "", ""

        if ev_dec is not None:
            ev_payload = _payload_digest_valid(ev_dec["payload_json"], ev_dec["digest"])
            if ev_payload is None:
                raise ValueError("V5_EXPORT_EVIDENCE_DECISION_DIGEST_INVALID")
            ev_digest = ev_dec["digest"]
            if (ev_payload.get("symbol") != row["symbol"]
                    or ev_payload.get("side") != row["side"]
                    or ev_payload.get("event_open_ms") != exp_payload["event_open_ms"]
                    or ev_payload.get("feature_digest") != exp_payload["feature_digest"]
                    or ev_payload.get("qualified") is not (row["status"] == "QUALIFIED")):
                raise ValueError("V5_EXPORT_EVIDENCE_DECISION_LINEAGE_MISMATCH")

        if entry is not None:
            entry_payload = _payload_digest_valid(entry["payload_json"], entry["digest"])
            if entry_payload is None:
                raise ValueError("V5_EXPORT_ENTRY_DIGEST_INVALID")
            entry_digest = entry["digest"]
            entry_fields = entry_payload.get("entry")
            if (ev_dec is None or row["status"] != "QUALIFIED"
                    or entry_payload.get("decision_digest") != ev_digest
                    or entry_payload.get("experience_decision_digest") != row["digest"]
                    or entry_payload.get("decision_id") != decision_id
                    or not isinstance(entry_fields, dict)
                    or entry_fields.get("decision_id") != decision_id
                    or entry_fields.get("symbol") != row["symbol"]
                    or entry_fields.get("side") != row["side"]):
                raise ValueError("V5_EXPORT_ENTRY_LINEAGE_MISMATCH")

        if outcome is not None:
            out_payload = _payload_digest_valid(outcome["payload_json"], outcome["digest"])
            if out_payload is None:
                raise ValueError("V5_EXPORT_OUTCOME_DIGEST_INVALID")
            outcome_digest = outcome["digest"]
            accounting = out_payload.get("accounting")
            if (entry is None or out_payload.get("decision_id") != decision_id
                    or out_payload.get("exit_policy_id") != exit_policy_id
                    or out_payload.get("status") != outcome["status"]
                    or (outcome["status"] == "SCORED" and (
                        not isinstance(accounting, dict)
                        or accounting.get("symbol") != row["symbol"]
                        or accounting.get("side") != row["side"]
                        or type(accounting.get("exit_time_ms")) is not int
                        or accounting.get("exit_time_ms") <= accounting.get("entry_time_ms", -1)
                    ))):
                raise ValueError("V5_EXPORT_OUTCOME_WITHOUT_MATCHED_ENTRY")
            if maturity_payload is not None:
                if (outcome["status"] != "SCORED" or not isinstance(accounting, dict)
                        or entry is None or funding_link is None or funding is None
                        or maturity_payload.get("decision_id") != decision_id
                        or maturity_payload.get("symbol") != row["symbol"]
                        or maturity_payload.get("entry_time_ms") != entry_fields.get("entry_time_ms")
                        or maturity_payload.get("exit_time_ms") != accounting.get("exit_time_ms")
                        or maturity_payload.get("funding_capture_digest") != funding_link["capture_digest"]
                        or maturity_payload.get("funding_proof_digest") != _digest(proof_payload)
                        or maturity_payload.get("accounting_digest") != _digest(accounting)
                        or maturity_payload.get("outcome_evidence_digest") != out_payload.get("evidence_digest")):
                    raise ValueError("V5_EXPORT_LABEL_MATURITY_OUTCOME_LINEAGE_MISMATCH")
                maturity_status = "VERIFIED_MATURE"
                used_maturity.add(decision_id)
        elif maturity_payload is not None:
            raise ValueError("V5_EXPORT_LABEL_MATURITY_WITHOUT_SCORED_OUTCOME")

        if row["status"] == "UNSCORABLE":
            status, reason = "UNSCORABLE", "DECISION_HAS_NO_COMPLETE_FEATURE_OR_MARKET_EVIDENCE"
        elif row["status"] == "REJECTED":
            if (counterfactual_policy is not None
                    and counterfactual_policy["status"] == "GROSS_ONLY_PENDING_COST_FUNDING_AND_MATURITY"):
                status, reason = "BLOCKED_INCOMPLETE_EXPORT_EVIDENCE", (
                    "ALL_DECISION_COUNTERFACTUAL_GROSS_ONLY; VERIFIED_BID_ASK_COST_FUNDING_AND_MATURITY_REQUIRED"
                )
            else:
                status, reason = "COUNTERFACTUAL_PENDING", "REJECTED_OPPORTUNITY_REQUIRES_COUNTERFACTUAL_ENTRY_POLICY"
                if counterfactual_policy is not None:
                    reason = "ALL_DECISION_COUNTERFACTUAL_PATH_NOT_SCORED:" + counterfactual_policy["status"]
                elif counterfactual is not None and counterfactual["status"] == "NOT_SELECTED_NO_ENTRY":
                    reason = "REJECTED_OPPORTUNITY_RETAINED_AS_NOT_SELECTED_NO_ENTRY; NOT A LOSS"
        elif entry is None:
            if (counterfactual_policy is not None
                    and counterfactual_policy["status"] == "GROSS_ONLY_PENDING_COST_FUNDING_AND_MATURITY"):
                status, reason = "BLOCKED_INCOMPLETE_EXPORT_EVIDENCE", (
                    "ALL_DECISION_COUNTERFACTUAL_GROSS_ONLY; VERIFIED_BID_ASK_COST_FUNDING_AND_MATURITY_REQUIRED"
                )
            elif counterfactual_policy is not None:
                status, reason = "COUNTERFACTUAL_PENDING", (
                    "ALL_DECISION_COUNTERFACTUAL_PATH_NOT_SCORED:" + counterfactual_policy["status"]
                )
            elif (counterfactual is not None
                    and counterfactual["status"] == "GROSS_ONLY_PENDING_COST_AND_FUNDING"):
                status, reason = "BLOCKED_INCOMPLETE_EXPORT_EVIDENCE", (
                    "COUNTERFACTUAL_GROSS_ONLY; VERIFIED_COST_AND_FUNDING_REQUIRED"
                )
            elif counterfactual is not None:
                status, reason = "COUNTERFACTUAL_PENDING", (
                    "COUNTERFACTUAL_PATH_NOT_SCORED:" + counterfactual["status"]
                )
            else:
                status, reason = "NO_ENTRY", "QUALIFIED_DECISION_WAS_NOT_VIRTUALLY_ENTERED"
        elif outcome is None:
            status, reason = "NO_OUTCOME", "SELECTED_EXIT_POLICY_OUTCOME_NOT_PERSISTED"
        elif outcome["status"] != "SCORED":
            status, reason = "UNSCORABLE", "SELECTED_EXIT_POLICY_OUTCOME_IS_UNSCORABLE"
        else:
            if context_link is None:
                status, reason = "BLOCKED_INCOMPLETE_EXPORT_EVIDENCE", (
                    "DECISION_MARKET_CONTEXT_LINK_MISSING"
                )
            elif funding_link is None or funding is None:
                status, reason = "BLOCKED_INCOMPLETE_EXPORT_EVIDENCE", (
                    "FUNDING_CAPTURE_LINK_OR_SOURCE_LEDGER_MISSING"
                )
            elif (proof_payload.get("complete") is not True or proof_payload.get("gaps")
                    or funding_link["evidence_digest"] != out_payload.get("evidence_digest")):
                status, reason = "BLOCKED_INCOMPLETE_EXPORT_EVIDENCE", (
                    "FUNDING_PROOF_INCOMPLETE_OR_OUTCOME_DIGEST_MISMATCH"
                )
            else:
                if (proof_payload.get("coverage_start_ms") > entry_fields.get("entry_time_ms", -1)
                        or proof_payload.get("coverage_end_ms") < accounting.get("exit_time_ms", -1)
                        or capture_row["coverage_start_ms"] != proof_payload.get("coverage_start_ms")
                        or capture_row["coverage_end_ms"] != proof_payload.get("coverage_end_ms")
                        or capture_row["captured_at_ms"] < proof_payload.get("coverage_end_ms", 0)):
                    raise ValueError("V5_EXPORT_FUNDING_COVERAGE_WINDOW_MISMATCH")
                if maturity_payload is None:
                    status, reason = "BLOCKED_INCOMPLETE_EXPORT_EVIDENCE", (
                        "LABEL_MATURITY_PROOF_MISSING"
                    )
                else:
                    status, reason = "BLOCKED_INCOMPLETE_EXPORT_EVIDENCE", (
                        "POINT_IN_TIME_FEATURE_EXPORT_AND_POPULATION_COVERAGE_REQUIRED"
                    )

        result.append(ExportCoverageRow(
            decision_id, exp_payload["event_open_ms"], row["symbol"], row["side"],
            row["status"], status, reason, row["digest"], ev_digest,
            entry_digest, outcome_digest, context_kind, context_batch_digest,
            context_record_digest, funding_capture_digest, exit_policy_id,
            counterfactual["batch_digest"] if counterfactual is not None else None,
            counterfactual["candle_batch_digest"] if counterfactual is not None else None,
            counterfactual["outcome_digest"] if counterfactual is not None else None,
            counterfactual["status"] if counterfactual is not None else None,
            counterfactual["reason"] if counterfactual is not None else None,
            counterfactual_policy["batch_digest"] if counterfactual_policy is not None else None,
            counterfactual_policy["plan_digest"] if counterfactual_policy is not None else None,
            counterfactual_policy["outcome_digest"] if counterfactual_policy is not None else None,
            counterfactual_policy["status"] if counterfactual_policy is not None else None,
            counterfactual_policy["reason"] if counterfactual_policy is not None else None,
            maturity_digest, maturity_status,
        ))

    if set(label_maturity_rows) != used_maturity:
        raise ValueError("V5_EXPORT_LABEL_MATURITY_ORPHAN_PROOF")
    payload = {
        "version": VERSION, "exit_policy_id": exit_policy_id,
        "rows": [asdict(item) for item in result],
        "training_examples": [],
        "order_authority": ORDER_AUTHORITY,
    }
    return ExportCoverageManifest(
        VERSION, exit_policy_id, tuple(result), _digest(payload), (), ORDER_AUTHORITY,
    )


def submit_order(*_args, **_kwargs):
    raise RuntimeError("V5_EVIDENCE_EXPORT_AUDIT_HAS_NO_ORDER_AUTHORITY")
