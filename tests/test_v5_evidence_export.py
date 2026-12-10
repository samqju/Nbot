import hashlib
import json
import sqlite3

import unittest

from nbot.observation.v5_evidence_export import audit_v5_evidence_export


def _digest(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def _setup(path, evidence=False):
    with sqlite3.connect(path) as db:
        if not evidence:
            db.executescript("""
                CREATE TABLE decision_records(
                    batch_digest TEXT, decision_id TEXT, symbol TEXT, side TEXT,
                    status TEXT, digest TEXT, payload_json TEXT
                );
                CREATE TABLE decision_context_links(
                    batch_digest TEXT, decision_id TEXT, context_kind TEXT,
                    context_batch_digest TEXT, context_record_digest TEXT,
                    digest TEXT, payload_json TEXT
                );
                CREATE TABLE market_refresh_records(
                    batch_digest TEXT, symbol TEXT, digest TEXT
                );
            """)
        else:
            db.executescript("""
                CREATE TABLE v5_decisions(
                    decision_id TEXT, payload_json TEXT, digest TEXT
                );
                CREATE TABLE v5_entries(
                    decision_id TEXT, payload_json TEXT, digest TEXT
                );
                CREATE TABLE v5_outcomes(
                    decision_id TEXT, exit_policy_id TEXT, status TEXT,
                    payload_json TEXT, digest TEXT
                );
            """)


def _experience_row(decision_id, status, symbol="BTCUSDT", side="LONG"):
    payload = {
        "decision_id": decision_id, "event_open_ms": 300000,
        "symbol": symbol, "side": side, "status": status,
        "reason": "fixture", "setup": "PULLBACK", "regime": "TREND",
        "feature_digest": "f" * 64, "cost_r_estimate": 0.1,
        "initial_stop_price": 99.0, "selection_policy_id": "policy-v1",
        "universe_digest": "a" * 64, "candle_batch_digest": "b" * 64,
    }
    digest = _digest(payload)
    return payload, digest


def test_audit_preserves_all_decisions_and_blocks_incomplete_training(tmp_path):
    exp, ev = tmp_path / "experience.db", tmp_path / "evidence.db"
    _setup(exp)
    _setup(ev, evidence=True)
    decisions = [
        _experience_row("qualified-entered", "QUALIFIED"),
        _experience_row("qualified-no-entry", "QUALIFIED", "ETHUSDT"),
        _experience_row("rejected", "REJECTED", "SOLUSDT"),
        _experience_row("unscorable", "UNSCORABLE", "XRPUSDT"),
    ]
    with sqlite3.connect(exp) as db:
        for payload, digest in decisions:
            db.execute(
                "INSERT INTO decision_records VALUES(?,?,?,?,?,?,?)",
                ("e" * 64, payload["decision_id"], payload["symbol"], payload["side"],
                 payload["status"], digest, json.dumps(payload, sort_keys=True,
                 separators=(",", ":"))),
            )
    entered, exp_digest = decisions[0]
    evidence_decision = {
        "v": "NBOT_V5_EVIDENCE_V1", "decision_id": entered["decision_id"],
        "event_open_ms": entered["event_open_ms"], "symbol": entered["symbol"],
        "side": entered["side"], "setup_id": entered["setup"], "qualified": True,
        "reason": entered["reason"], "feature_digest": entered["feature_digest"],
        "selection_policy_id": entered["selection_policy_id"],
    }
    evidence_decision_digest = _digest(evidence_decision)
    entry_payload = {
        "v": "NBOT_V5_EVIDENCE_V1", "decision_id": entered["decision_id"],
        "decision_digest": evidence_decision_digest,
        "experience_decision_digest": exp_digest,
        "entry": {"decision_id": entered["decision_id"], "symbol": entered["symbol"],
                  "side": entered["side"]},
    }
    outcome_payload = {
        "v": "NBOT_V5_EVIDENCE_V1", "decision_id": entered["decision_id"],
        "exit_policy_id": "FIXED_2R_V1", "status": "SCORED",
        "evidence_digest": "c" * 64, "unscorable_reason": None,
        "accounting": {"net_r": 1.2, "symbol": entered["symbol"],
                       "side": entered["side"], "entry_time_ms": 300000,
                       "exit_time_ms": 14430000},
    }
    context_payload = {
        "decision_batch_digest": "e" * 64,
        "decision_id": entered["decision_id"],
        "event_open_ms": entered["event_open_ms"],
        "symbol": entered["symbol"], "side": entered["side"],
        "decision_digest": exp_digest,
        "context_kind": "UNIVERSE_SNAPSHOT",
        "context_batch_digest": entered["universe_digest"],
        "context_record_digest": "d" * 64,
    }
    with sqlite3.connect(exp) as db:
        db.execute("INSERT INTO decision_context_links VALUES(?,?,?,?,?,?,?)",
                   (context_payload["decision_batch_digest"], entered["decision_id"],
                    context_payload["context_kind"], context_payload["context_batch_digest"],
                    context_payload["context_record_digest"], _digest(context_payload),
                    json.dumps(context_payload, sort_keys=True, separators=(",", ":"))))
    with sqlite3.connect(ev) as db:
        db.execute("INSERT INTO v5_decisions VALUES(?,?,?)",
                   (entered["decision_id"], json.dumps(evidence_decision),
                    evidence_decision_digest))
        db.execute("INSERT INTO v5_entries VALUES(?,?,?)",
                   (entered["decision_id"], json.dumps(entry_payload),
                    _digest(entry_payload)))
        db.execute("INSERT INTO v5_outcomes VALUES(?,?,?,?,?)",
                   (entered["decision_id"], "FIXED_2R_V1", "SCORED",
                    json.dumps(outcome_payload), _digest(outcome_payload)))

    manifest = audit_v5_evidence_export(exp, ev)
    assert len(manifest.rows) == 4
    statuses = {row.decision_id: row.export_status for row in manifest.rows}
    assert statuses == {
        "qualified-entered": "BLOCKED_INCOMPLETE_EXPORT_EVIDENCE",
        "qualified-no-entry": "NO_ENTRY",
        "rejected": "COUNTERFACTUAL_PENDING",
        "unscorable": "UNSCORABLE",
    }
    assert manifest.training_examples == ()
    assert manifest.counts["COUNTERFACTUAL_PENDING"] == 1
    entered_row = next(row for row in manifest.rows
                       if row.decision_id == "qualified-entered")
    assert entered_row.market_context_kind == "UNIVERSE_SNAPSHOT"
    assert "FUNDING_PROOF_LINEAGE" in entered_row.reason


def test_audit_rejects_tampered_experience_decision(tmp_path):
    exp, ev = tmp_path / "experience.db", tmp_path / "evidence.db"
    _setup(exp)
    _setup(ev, evidence=True)
    payload, digest = _experience_row("bad", "REJECTED")
    payload["reason"] = "tampered"
    with sqlite3.connect(exp) as db:
        db.execute("INSERT INTO decision_records VALUES(?,?,?,?,?,?,?)",
                   ("e" * 64, "bad", payload["symbol"], payload["side"],
                    payload["status"], digest, json.dumps(payload)))
    with unittest.TestCase().assertRaisesRegex(ValueError, "V5_EXPORT_EXPERIENCE_DECISION_DIGEST_INVALID"):
        audit_v5_evidence_export(exp, ev)
