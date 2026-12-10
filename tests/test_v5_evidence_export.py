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
    assert "FUNDING_CAPTURE_LINK" in entered_row.reason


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


def test_counterfactual_ledger_is_joined_by_exact_decision_and_context(tmp_path):
    exp, ev, cf = (tmp_path / "experience.db", tmp_path / "evidence.db",
                   tmp_path / "counterfactual_outcomes.db")
    _setup(exp)
    _setup(ev, evidence=True)
    decisions = [
        _experience_row("qualified-gross-only", "QUALIFIED"),
        _experience_row("qualified-second", "QUALIFIED", "ETHUSDT"),
        _experience_row("rejected", "REJECTED", "SOLUSDT"),
        _experience_row("unscorable", "UNSCORABLE", "XRPUSDT"),
    ]
    links = {}
    with sqlite3.connect(exp) as db:
        for payload, decision_digest in decisions:
            batch_digest = "e" * 64
            db.execute(
                "INSERT INTO decision_records VALUES(?,?,?,?,?,?,?)",
                (batch_digest, payload["decision_id"], payload["symbol"], payload["side"],
                 payload["status"], decision_digest,
                 json.dumps(payload, sort_keys=True, separators=(",", ":"))),
            )
            context = {
                "decision_batch_digest": batch_digest,
                "decision_id": payload["decision_id"],
                "event_open_ms": payload["event_open_ms"],
                "symbol": payload["symbol"], "side": payload["side"],
                "decision_digest": decision_digest,
                "context_kind": "UNIVERSE_SNAPSHOT",
                "context_batch_digest": payload["universe_digest"],
                "context_record_digest": "d" * 64,
            }
            link_digest = _digest(context)
            links[payload["decision_id"]] = (context, link_digest)
            db.execute(
                "INSERT INTO decision_context_links VALUES(?,?,?,?,?,?,?)",
                (batch_digest, payload["decision_id"], "UNIVERSE_SNAPSHOT",
                 payload["universe_digest"], "d" * 64, link_digest,
                 json.dumps(context, sort_keys=True, separators=(",", ":"))),
            )

    with sqlite3.connect(cf) as db:
        db.executescript("""
            CREATE TABLE v5_cf_outcome_batches(
                digest TEXT PRIMARY KEY,simulator_version TEXT,policy_id TEXT,
                decision_batch_digest TEXT,candle_batch_digest TEXT,
                decision_as_of_ms INTEGER,row_count INTEGER,payload_json TEXT
            );
            CREATE TABLE v5_cf_outcomes(
                batch_digest TEXT,decision_id TEXT,symbol TEXT,side TEXT,
                decision_status TEXT,status TEXT,reason TEXT,decision_digest TEXT,
                context_kind TEXT,context_batch_digest TEXT,context_record_digest TEXT,
                context_link_digest TEXT,candle_coverage_digest TEXT,payload_json TEXT,digest TEXT
            );
        """)
        batch_payload = {
            "version": "NBOT_V5_COUNTERFACTUAL_OUTCOMES_V1",
            "simulator_version": "NBOT_V5_COUNTERFACTUAL_SHADOW_V1",
            "policy_id": "FIRST_FUTURE_OPEN_FIXED_2R_OHLC_GROSS_V1",
            "decision_batch_digest": "e" * 64,
            "candle_batch_digest": "f" * 64,
            "simulation_digest": "c" * 64,
            "decision_as_of_ms": 600000,
            "row_count": len(decisions),
            "order_authority": "NONE",
        }
        batch_digest = _digest(batch_payload)
        db.execute(
            "INSERT INTO v5_cf_outcome_batches VALUES(?,?,?,?,?,?,?,?)",
            (batch_digest, batch_payload["simulator_version"], batch_payload["policy_id"],
             batch_payload["decision_batch_digest"], batch_payload["candle_batch_digest"],
             batch_payload["decision_as_of_ms"], batch_payload["row_count"],
             json.dumps(batch_payload, sort_keys=True, separators=(",", ":"))),
        )
        for payload, decision_digest in decisions:
            context, context_link_digest = links[payload["decision_id"]]
            if payload["status"] != "QUALIFIED":
                cf_status = "NOT_SELECTED_NO_ENTRY"
                reason = "DECISION_WAS_NOT_QUALIFIED; NOT COUNTED AS A LOSS"
            else:
                cf_status = "GROSS_ONLY_PENDING_COST_AND_FUNDING"
                reason = "FOUR_HOUR_HORIZON_CLOSE"
            outcome = {
                "decision_id": payload["decision_id"], "symbol": payload["symbol"],
                "side": payload["side"], "decision_status": payload["status"],
                "status": cf_status, "reason": reason,
                "entry_time_ms": 600000 if payload["status"] == "QUALIFIED" else None,
                "entry_reference_price": 100.0 if payload["status"] == "QUALIFIED" else None,
                "stop_reference_price": payload["initial_stop_price"],
                "target_reference_price": 102.0 if payload["status"] == "QUALIFIED" else None,
                "exit_time_ms": 14400000 if payload["status"] == "QUALIFIED" else None,
                "exit_reference_price": 101.0 if payload["status"] == "QUALIFIED" else None,
                "gross_r": 1.0 if payload["status"] == "QUALIFIED" else None,
                "bars_examined": 48 if payload["status"] == "QUALIFIED" else 0,
                "decision_digest": decision_digest,
                "candle_coverage_digest": "b" * 64,
                "policy_id": batch_payload["policy_id"],
            }
            row_digest = _digest({
                "simulation_digest": batch_payload["simulation_digest"],
                "decision_batch_digest": batch_payload["decision_batch_digest"],
                "candle_batch_digest": batch_payload["candle_batch_digest"],
                "decision_context_link_digest": context_link_digest,
                "result": outcome,
            })
            db.execute(
                "INSERT INTO v5_cf_outcomes VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (batch_digest, payload["decision_id"], payload["symbol"], payload["side"],
                 payload["status"], cf_status, reason, decision_digest,
                 context["context_kind"], context["context_batch_digest"],
                 context["context_record_digest"], context_link_digest, "b" * 64,
                 json.dumps(outcome, sort_keys=True, separators=(",", ":")), row_digest),
            )

    manifest = audit_v5_evidence_export(exp, ev, counterfactual_path=cf)
    rows = {row.decision_id: row for row in manifest.rows}
    assert rows["qualified-gross-only"].counterfactual_status == "GROSS_ONLY_PENDING_COST_AND_FUNDING"
    assert rows["qualified-gross-only"].export_status == "BLOCKED_INCOMPLETE_EXPORT_EVIDENCE"
    assert "VERIFIED_COST_AND_FUNDING_REQUIRED" in rows["qualified-gross-only"].reason
    assert rows["rejected"].counterfactual_status == "NOT_SELECTED_NO_ENTRY"
    assert rows["rejected"].export_status == "COUNTERFACTUAL_PENDING"
    assert "NOT A LOSS" in rows["rejected"].reason
    assert rows["unscorable"].counterfactual_status == "NOT_SELECTED_NO_ENTRY"
    assert rows["unscorable"].export_status == "UNSCORABLE"
    assert all(row.counterfactual_outcome_digest for row in rows.values())
    assert manifest.training_examples == ()

    # A different, internally valid context link cannot be substituted after
    # the counterfactual outcome has been persisted.
    changed_context = dict(links["rejected"][0])
    changed_context["context_record_digest"] = "9" * 64
    with sqlite3.connect(exp) as db:
        db.execute(
            "UPDATE decision_context_links SET context_record_digest=?,digest=?,payload_json=? "
            "WHERE decision_id=?",
            ("9" * 64, _digest(changed_context),
             json.dumps(changed_context, sort_keys=True, separators=(",", ":")), "rejected"),
        )
    with unittest.TestCase().assertRaisesRegex(
        ValueError, "V5_EXPORT_COUNTERFACTUAL_DECISION_CONTEXT_MISMATCH"
    ):
        audit_v5_evidence_export(exp, ev, counterfactual_path=cf)

def test_uniform_all_decision_policy_ledger_is_joined_and_gross_paths_stay_blocked(tmp_path):
    exp, ev, policy = (tmp_path / "experience.db", tmp_path / "evidence.db",
                       tmp_path / "counterfactual_policy.db")
    _setup(exp)
    _setup(ev, evidence=True)
    decisions = [
        _experience_row("qualified", "QUALIFIED"),
        _experience_row("rejected", "REJECTED", "ETHUSDT"),
        _experience_row("unscorable", "UNSCORABLE", "SOLUSDT"),
    ]
    contexts = {}
    with sqlite3.connect(exp) as db:
        for payload, decision_digest in decisions:
            batch = "e" * 64
            db.execute(
                "INSERT INTO decision_records VALUES(?,?,?,?,?,?,?)",
                (batch, payload["decision_id"], payload["symbol"], payload["side"],
                 payload["status"], decision_digest,
                 json.dumps(payload, sort_keys=True, separators=(",", ":"))),
            )
            context = {
                "decision_batch_digest": batch, "decision_id": payload["decision_id"],
                "event_open_ms": payload["event_open_ms"], "symbol": payload["symbol"],
                "side": payload["side"], "decision_digest": decision_digest,
                "context_kind": "UNIVERSE_SNAPSHOT",
                "context_batch_digest": payload["universe_digest"],
                "context_record_digest": "d" * 64,
            }
            link_digest = _digest(context)
            contexts[payload["decision_id"]] = link_digest
            db.execute(
                "INSERT INTO decision_context_links VALUES(?,?,?,?,?,?,?)",
                (batch, payload["decision_id"], "UNIVERSE_SNAPSHOT",
                 payload["universe_digest"], "d" * 64, link_digest,
                 json.dumps(context, sort_keys=True, separators=(",", ":"))),
            )

    with sqlite3.connect(policy) as db:
        db.executescript("""
            CREATE TABLE v5_cf_policy_batches(
                digest TEXT PRIMARY KEY,version TEXT,policy_id TEXT,
                decision_batch_digest TEXT,decision_candle_batch_digest TEXT,
                future_candle_batch_digest TEXT,plan_batch_digest TEXT,
                decision_as_of_ms INTEGER,row_count INTEGER,payload_json TEXT
            );
            CREATE TABLE v5_cf_policy_outcomes(
                batch_digest TEXT,decision_id TEXT,symbol TEXT,side TEXT,
                decision_status TEXT,plan_status TEXT,status TEXT,reason TEXT,
                decision_digest TEXT,plan_digest TEXT,context_link_digest TEXT,
                payload_json TEXT,digest TEXT
            );
        """)
        batch_payload = {
            "version": "NBOT_V5_COUNTERFACTUAL_POLICY_OUTCOMES_V1",
            "simulation_version": "NBOT_V5_COUNTERFACTUAL_POLICY_SHADOW_V1",
            "policy_id": "ALL_DECISIONS_ATR1_FIXED2R_OHLC_GROSS_V1",
            "decision_batch_digest": "e" * 64,
            "decision_candle_batch_digest": "a" * 64,
            "future_candle_batch_digest": "b" * 64,
            "plan_batch_digest": "c" * 64,
            "simulation_digest": "f" * 64,
            "decision_as_of_ms": 14400000,
            "row_count": len(decisions), "order_authority": "NONE",
        }
        batch_digest = _digest(batch_payload)
        db.execute(
            "INSERT INTO v5_cf_policy_batches VALUES(?,?,?,?,?,?,?,?,?,?)",
            (batch_digest, batch_payload["simulation_version"], batch_payload["policy_id"],
             batch_payload["decision_batch_digest"], batch_payload["decision_candle_batch_digest"],
             batch_payload["future_candle_batch_digest"], batch_payload["plan_batch_digest"],
             batch_payload["decision_as_of_ms"], batch_payload["row_count"],
             json.dumps(batch_payload, sort_keys=True, separators=(",", ":"))),
        )
        for payload, decision_digest in decisions:
            status = ("NO_PLAN" if payload["status"] == "UNSCORABLE"
                      else "GROSS_ONLY_PENDING_COST_FUNDING_AND_MATURITY")
            reason = "MISSING_PLAN" if status == "NO_PLAN" else "FOUR_HOUR_HORIZON_CLOSE"
            result = {
                "decision_id": payload["decision_id"], "symbol": payload["symbol"],
                "side": payload["side"], "decision_status": payload["status"],
                "plan_status": "NO_PLAN" if status == "NO_PLAN" else "PLANNED",
                "status": status, "reason": reason,
                "entry_time_ms": None if status == "NO_PLAN" else 600000,
                "entry_reference_price": None if status == "NO_PLAN" else 100.0,
                "stop_reference_price": None if status == "NO_PLAN" else 99.0,
                "target_reference_price": None if status == "NO_PLAN" else 102.0,
                "exit_time_ms": None if status == "NO_PLAN" else 14400000,
                "exit_reference_price": None if status == "NO_PLAN" else 101.0,
                "gross_r": None if status == "NO_PLAN" else 1.0,
                "bars_examined": 0 if status == "NO_PLAN" else 48,
                "decision_digest": decision_digest, "plan_digest": "9" * 64,
                "decision_candle_coverage_digest": "7" * 64,
                "future_candle_coverage_digest": "8" * 64,
                "policy_id": batch_payload["policy_id"],
            }
            row_digest = _digest({
                "batch_digest": batch_digest,
                "context_link_digest": contexts[payload["decision_id"]],
                "result": result,
            })
            db.execute(
                "INSERT INTO v5_cf_policy_outcomes VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (batch_digest, payload["decision_id"], payload["symbol"], payload["side"],
                 payload["status"], result["plan_status"], status, reason, decision_digest,
                 result["plan_digest"], contexts[payload["decision_id"]],
                 json.dumps(result, sort_keys=True, separators=(",", ":")), row_digest),
            )

    manifest = audit_v5_evidence_export(exp, ev, counterfactual_policy_path=policy)
    rows = {row.decision_id: row for row in manifest.rows}
    assert rows["qualified"].counterfactual_policy_status == "GROSS_ONLY_PENDING_COST_FUNDING_AND_MATURITY"
    assert rows["qualified"].export_status == "BLOCKED_INCOMPLETE_EXPORT_EVIDENCE"
    assert rows["rejected"].counterfactual_policy_status == "GROSS_ONLY_PENDING_COST_FUNDING_AND_MATURITY"
    assert rows["rejected"].export_status == "BLOCKED_INCOMPLETE_EXPORT_EVIDENCE"
    assert "BID_ASK_COST_FUNDING_AND_MATURITY" in rows["rejected"].reason
    assert rows["unscorable"].counterfactual_policy_status == "NO_PLAN"
    assert rows["unscorable"].export_status == "UNSCORABLE"
    assert all(row.counterfactual_policy_outcome_digest for row in rows.values())
    assert manifest.training_examples == ()

    with sqlite3.connect(policy) as db:
        db.execute(
            "UPDATE v5_cf_policy_outcomes SET reason='tampered' WHERE decision_id='rejected'"
        )
    with unittest.TestCase().assertRaisesRegex(
        ValueError, "V5_EXPORT_COUNTERFACTUAL_POLICY_OUTCOME_LINEAGE_INVALID"
    ):
        audit_v5_evidence_export(exp, ev, counterfactual_policy_path=policy)



def test_label_maturity_proof_loader_verifies_decision_and_clock_lineage(tmp_path):
    from nbot.observation.v5_evidence_export import _load_label_maturity_proofs

    path = tmp_path / "label_maturity.db"
    before_ms = 90_000_000
    after_ms = before_ms
    clock_digest = _digest({
        "source": "BINANCE_USDM_PUBLIC_SERVER_TIME",
        "before_ms": before_ms, "after_ms": after_ms,
    })
    payload = {
        "version": "NBOT_V5_LABEL_MATURITY_V1",
        "policy_id": "V5_FUNDING_CAPTURE_PLUS_24H_FINALITY_DELAY_V1",
        "decision_id": "decision-1", "symbol": "BTCUSDT",
        "entry_time_ms": 1_000, "exit_time_ms": 2_000,
        "funding_capture_digest": "a" * 64,
        "funding_proof_digest": "b" * 64,
        "accounting_digest": "c" * 64,
        "outcome_evidence_digest": "d" * 64,
        "funding_captured_at_ms": 3_000,
        "mature_at_ms": 86_403_000, "recorded_at_ms": after_ms,
        "clock_before_ms": before_ms, "clock_after_ms": after_ms,
        "clock_source_digest": clock_digest,
        "finality_delay_ms": 86_400_000, "order_authority": "NONE",
    }
    payload["digest"] = _digest(payload)
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE v5_maturity_metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL);
            CREATE TABLE v5_label_maturity_proofs(
                digest TEXT PRIMARY KEY,decision_id TEXT,symbol TEXT,
                funding_capture_digest TEXT,accounting_digest TEXT,
                outcome_evidence_digest TEXT,mature_at_ms INTEGER,payload_json TEXT
            );
        """)
        db.executemany(
            "INSERT INTO v5_maturity_metadata VALUES(?,?)",
            [("version", "NBOT_V5_LABEL_MATURITY_V1"), ("order_authority", "NONE")],
        )
        db.execute(
            "INSERT INTO v5_label_maturity_proofs VALUES(?,?,?,?,?,?,?,?)",
            (payload["digest"], payload["decision_id"], payload["symbol"],
             payload["funding_capture_digest"], payload["accounting_digest"],
             payload["outcome_evidence_digest"], payload["mature_at_ms"],
             json.dumps(payload, sort_keys=True, separators=(",", ":"))),
        )

    loaded = _load_label_maturity_proofs(path)
    assert loaded["decision-1"]["digest"] == payload["digest"]
    assert loaded["decision-1"]["outcome_evidence_digest"] == "d" * 64

    with sqlite3.connect(path) as db:
        changed = dict(payload)
        changed["symbol"] = "ETHUSDT"
        db.execute(
            "UPDATE v5_label_maturity_proofs SET payload_json=? WHERE decision_id=?",
            (json.dumps(changed, sort_keys=True, separators=(",", ":")), "decision-1"),
        )
    with unittest.TestCase().assertRaisesRegex(
        ValueError, "V5_EXPORT_LABEL_MATURITY_PROOF_INVALID"
    ):
        _load_label_maturity_proofs(path)
