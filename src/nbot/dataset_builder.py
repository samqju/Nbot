"""Deterministic point-in-time dataset construction for M2."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from .context import Regime
from .dataset import (
    DatasetContractError,
    DatasetManifest,
    DatasetRow,
    OutcomeRecord,
    _digest,
)
from .domain import DecisionStatus, OutcomeStatus, Side, TradeStatus
from .evidence import EvidenceStore
from .identity import stable_id
from .outcomes import OutcomeProjectionError, OutcomeProjector
from .paper import PaperRecoveryError, PaperTrade


class DatasetBuildError(RuntimeError):
    """The evidence population cannot produce a trustworthy dataset."""


@dataclass(frozen=True, slots=True)
class DatasetBuildResult:
    outcomes: tuple[OutcomeRecord, ...]
    rows: tuple[DatasetRow, ...]
    manifest: DatasetManifest


def _record_time_ms(record) -> int:
    return int(record.occurred_at.astimezone(timezone.utc).timestamp() * 1000)


def _decision_time_ms(value: object) -> int:
    if not isinstance(value, str):
        raise DatasetBuildError("decision timestamp is missing")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise DatasetBuildError("decision timestamp is invalid") from exc
    if parsed.tzinfo is None:
        raise DatasetBuildError("decision timestamp must include a timezone")
    return int(parsed.astimezone(timezone.utc).timestamp() * 1000)


def _decimal(value: object, field: str, *, optional: bool = False) -> Decimal | None:
    if value is None and optional:
        return None
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise DatasetBuildError(f"invalid decimal feature: {field}") from exc
    if not result.is_finite():
        raise DatasetBuildError(f"non-finite decimal feature: {field}")
    return result


def _record_content(record) -> dict[str, object]:
    return {
        "record_id": record.record_id,
        "record_type": record.record_type,
        "schema_version": record.schema_version,
        "occurred_at": record.occurred_at.isoformat(),
        "payload": record.payload,
        "config_digest": record.config_digest,
    }


class DatasetBuilder:
    """Builds immutable dataset rows and a manifest from verified outcomes."""

    POPULATION_DEFINITION = "actual-paper-trades-only-v1"
    MATURITY_RULE_VERSION = "closed-funded-trade-v1"
    FEATURE_SCHEMA_ID = "decision-context-v1"
    STRUCTURE_FEATURE_SCHEMA_ID = "decision-structure-v1"

    def __init__(
        self,
        evidence_store: EvidenceStore,
        code_revision: str,
        config_digest: str,
        feature_schema_id: str = FEATURE_SCHEMA_ID,
        label_rule_version: str = "realized-after-cost-v1",
        maturity_rule_version: str = MATURITY_RULE_VERSION,
        archive_dir: str | None = None,
    ) -> None:
        if not isinstance(code_revision, str) or not code_revision.strip():
            raise ValueError("code_revision must be non-empty")
        if not isinstance(feature_schema_id, str) or not feature_schema_id.strip():
            raise ValueError("feature_schema_id must be non-empty")
        self._store = evidence_store
        self._code_revision = code_revision
        self._config_digest = config_digest
        self._feature_schema_id = feature_schema_id
        self._label_rule_version = label_rule_version
        self._maturity_rule_version = maturity_rule_version
        self._archive_dir = archive_dir
        self._projector = OutcomeProjector(evidence_store, label_rule_version, archive_dir)

    def build(self, build_as_of_ms: int) -> DatasetBuildResult:
        if type(build_as_of_ms) is not int or build_as_of_ms < 0:
            raise ValueError("build_as_of_ms must be a non-negative integer")
        integrity = self._store.verify_integrity()
        if not integrity.ok or self._store.safe_hold:
            raise DatasetBuildError("evidence store integrity is not verified")
        try:
            outcomes = self._projector.project(build_as_of_ms)
        except OutcomeProjectionError as exc:
            raise DatasetBuildError(str(exc)) from exc

        records = [
            record for record in (
                self._store.iter_records_with_archive(self._archive_dir)
                if self._archive_dir is not None else self._store.iter_records()
            )
            if _record_time_ms(record) <= build_as_of_ms
            and not record.record_type.startswith("outcome.")
            and record.record_type not in {"dataset.row", "dataset.manifest"}
        ]
        by_id = {record.record_id: record for record in records}
        decisions = [record for record in records if record.record_type == "market.decision"]
        snapshots = {
            record.payload.get("snapshot_id"): record
            for record in records if record.record_type == "market.snapshot"
        }
        contexts = {
            record.payload.get("context_id"): record
            for record in records if record.record_type == "market.context"
        }
        paper_groups: dict[str, list] = defaultdict(list)
        for record in records:
            if record.record_type in {
                "paper.trade.opened", "paper.trade.closed", "paper.trade.unresolved",
                "paper.trade.partially_closed", "paper.trade.stop_amended",
            }:
                trade_id = record.payload.get("trade_id")
                if not isinstance(trade_id, str) or not trade_id:
                    raise DatasetBuildError("paper event has no trade_id")
                paper_groups[trade_id].append(record)

        if not decisions and not paper_groups:
            raise DatasetBuildError("no decision or paper-trade population exists")

        decision_counts = Counter()
        decision_times = []
        population_source_ids: set[str] = set()
        for record in decisions:
            status = record.payload.get("status")
            if status not in {item.value for item in DecisionStatus}:
                raise DatasetBuildError("decision record has an unknown status")
            decision_counts[status] += 1
            decision_times.append(_decision_time_ms(record.payload.get("decision_time")))
            population_source_ids.add(record.record_id)
            scan_id = record.payload.get("scan_id")
            context_id = record.payload.get("context_id")
            if scan_id in snapshots:
                population_source_ids.add(snapshots[scan_id].record_id)
            if context_id in contexts:
                population_source_ids.add(contexts[context_id].record_id)

        lifecycle_counts = {status.value: 0 for status in TradeStatus}
        for trade_events in paper_groups.values():
            opens = [item for item in trade_events if item.record_type == "paper.trade.opened"]
            terminals = [
                item for item in trade_events
                if item.record_type in {"paper.trade.closed", "paper.trade.unresolved"}
            ]
            if len(opens) == 1 and not terminals:
                lifecycle_counts[TradeStatus.OPEN.value] += 1
            elif len(opens) == 1 and len(terminals) == 1:
                if terminals[0].record_type == "paper.trade.closed":
                    lifecycle_counts[TradeStatus.CLOSED.value] += 1
                else:
                    lifecycle_counts[TradeStatus.UNRESOLVED.value] += 1
            else:
                lifecycle_counts[TradeStatus.INVALID.value] += 1

        outcomes_by_trade = {item.trade_id: item for item in outcomes}
        if set(outcomes_by_trade) != set(paper_groups):
            raise DatasetBuildError("outcome projection does not cover every paper-trade lifecycle")

        rows: list[DatasetRow] = []
        immature_ids: set[str] = set()
        excluded_ids: set[str] = set()
        exclusion_reasons: Counter[str] = Counter()
        for outcome in outcomes:
            population_source_ids.update(outcome.source_record_ids)
            if outcome.status == OutcomeStatus.IMMATURE:
                immature_ids.add(outcome.trade_id)
            elif outcome.status == OutcomeStatus.EXCLUDED:
                excluded_ids.add(outcome.trade_id)
                for reason in outcome.reason_codes:
                    exclusion_reasons[reason] += 1
            elif outcome.status == OutcomeStatus.MATURE:
                try:
                    rows.append(self._build_row(outcome, by_id))
                except DatasetBuildError as exc:
                    excluded_ids.add(outcome.trade_id)
                    exclusion_reasons[exc.args[0]] += 1
            else:
                raise DatasetBuildError("unknown outcome status")

        for record_id in population_source_ids:
            if record_id not in by_id:
                raise DatasetBuildError(f"dataset source record is missing: {record_id}")
        if not population_source_ids:
            raise DatasetBuildError("dataset source population is empty")

        rows.sort(key=lambda item: item.sample_id)
        included_sample_ids = tuple(item.sample_id for item in rows)
        included_row_digests = tuple(item.row_lineage_digest for item in rows)
        immature_trade_ids = tuple(sorted(immature_ids))
        excluded_trade_ids = tuple(sorted(excluded_ids))
        source_record_ids = tuple(sorted(population_source_ids))
        source_population_digest = _digest([
            _record_content(by_id[record_id]) for record_id in source_record_ids
        ])
        execution_policy_digests = tuple(sorted({
            item.execution_policy_digest for item in outcomes
            if item.execution_policy_digest is not None
        }))
        feature_coverage = self._feature_coverage(rows)
        outcome_times = [item.observed_at_ms for item in outcomes]
        manifest = DatasetManifest.build(
            schema_version=1,
            build_as_of_ms=build_as_of_ms,
            population_definition=self.POPULATION_DEFINITION,
            feature_schema_id=self._feature_schema_id,
            label_rule_version=self._label_rule_version,
            maturity_rule_version=self._maturity_rule_version,
            code_revision=self._code_revision,
            config_digest=self._config_digest,
            execution_policy_digests=execution_policy_digests,
            decision_count=len(decisions),
            selected_decision_count=decision_counts[DecisionStatus.SELECTED.value],
            rejected_decision_count=decision_counts[DecisionStatus.REJECTED.value],
            unscorable_decision_count=decision_counts[DecisionStatus.UNSCORABLE.value],
            actual_trade_count=len(paper_groups),
            paper_trade_lifecycle_counts=lifecycle_counts,
            mature_trade_count=len(rows),
            immature_trade_count=len(immature_trade_ids),
            excluded_trade_count=len(excluded_trade_ids),
            included_sample_ids=included_sample_ids,
            included_row_digests=included_row_digests,
            immature_trade_ids=immature_trade_ids,
            excluded_trade_ids=excluded_trade_ids,
            exclusion_reason_counts=dict(sorted(exclusion_reasons.items())),
            source_record_ids=source_record_ids,
            first_decision_time_ms=min(decision_times) if decision_times else None,
            last_decision_time_ms=max(decision_times) if decision_times else None,
            first_outcome_time_ms=min(outcome_times) if outcome_times else None,
            last_outcome_time_ms=max(outcome_times) if outcome_times else None,
            feature_coverage=feature_coverage,
            source_population_digest=source_population_digest,
        )

        for row in rows:
            self._store.append(row.to_record_envelope())
        self._store.append(manifest.to_record_envelope())
        if not self._store.verify_integrity().ok or self._store.safe_hold:
            raise DatasetBuildError("evidence integrity failed after dataset persistence")
        return DatasetBuildResult(tuple(outcomes), tuple(rows), manifest)

    def _build_row(self, outcome: OutcomeRecord, by_id: Mapping[str, object]) -> DatasetRow:
        linked = [by_id[item] for item in outcome.source_record_ids if item in by_id]
        decision_record = next(
            (item for item in linked if item.record_type == "market.decision"), None
        )
        snapshot_record = next(
            (item for item in linked if item.record_type == "market.snapshot"
             and item.payload.get("snapshot_id") == next(
                 (source.payload.get("scan_id") for source in linked if source.record_type == "market.decision"),
                 None,
             )),
            None,
        )
        context_record = next(
            (item for item in linked if item.record_type == "market.context"
             and item.payload.get("context_id") == next(
                 (source.payload.get("context_id") for source in linked if source.record_type == "market.decision"),
                 None,
             )),
            None,
        )
        structure_record = next(
            (item for item in linked if item.record_type == "market.structure"), None
        )
        close_record = next(
            (item for item in linked if item.record_type == "paper.trade.closed"), None
        )
        if any(item is None for item in (decision_record, snapshot_record, context_record, close_record)):
            raise DatasetBuildError("DATASET_FEATURE_SOURCE_MISSING")
        try:
            trade = PaperTrade.from_record_envelope(close_record)
        except PaperRecoveryError as exc:
            raise DatasetBuildError("DATASET_PAPER_TRADE_INVALID") from exc

        decision = decision_record.payload
        snapshot = snapshot_record.payload
        context = context_record.payload
        decision_time = _decision_time_ms(decision.get("decision_time"))
        if (
            decision.get("status") != DecisionStatus.SELECTED.value
            or decision.get("decision_id") != outcome.decision_id
            or decision.get("scan_id") != trade.scan_id
            or decision.get("context_id") != trade.context_id
        ):
            raise DatasetBuildError("DATASET_DECISION_LINK_INVALID")
        observation = next(
            (
                item for item in snapshot.get("observations", [])
                if isinstance(item, Mapping) and item.get("symbol") == trade.symbol
            ),
            None,
        )
        if observation is None or not isinstance(observation.get("quote"), Mapping):
            raise DatasetBuildError("DATASET_DECISION_QUOTE_MISSING")
        quote = observation["quote"]
        ticker = observation.get("ticker")
        if not isinstance(ticker, Mapping):
            raise DatasetBuildError("DATASET_DECISION_TICKER_MISSING")
        bid = _decimal(quote.get("bid_price"), "bid_price")
        ask = _decimal(quote.get("ask_price"), "ask_price")
        bid_qty = _decimal(quote.get("bid_quantity"), "bid_quantity")
        ask_qty = _decimal(quote.get("ask_quantity"), "ask_quantity")
        if bid is None or ask is None or bid_qty is None or ask_qty is None or bid <= 0 or ask <= bid:
            raise DatasetBuildError("DATASET_DECISION_QUOTE_INVALID")
        mid = (bid + ask) / Decimal("2")
        depth = bid_qty + ask_qty
        spread_bps = (ask - bid) / mid * Decimal("10000")
        imbalance = (bid_qty - ask_qty) / depth if depth > 0 else None
        quote_time_ms = quote.get("time_ms")
        if type(quote_time_ms) is not int or quote_time_ms > decision_time:
            raise DatasetBuildError("DATASET_FEATURE_AFTER_DECISION")
        features = {
            "price_change_24h_pct": _decimal(decision.get("price_change_percent"), "price_change_percent", optional=True),
            "quote_volume_usdt": _decimal(decision.get("quote_volume_usdt"), "quote_volume_usdt", optional=True),
            "btc_change_percent": _decimal(context.get("btc_change_percent"), "btc_change_percent", optional=True),
            "market_breadth_fraction": _decimal(context.get("breadth_fraction"), "breadth_fraction", optional=True),
            "market_positive_symbols": context.get("positive_symbols"),
            "market_negative_symbols": context.get("negative_symbols"),
            "market_flat_symbols": context.get("flat_symbols"),
            "decision_spread_bps": spread_bps,
            "decision_book_imbalance": imbalance,
            "decision_quote_age_ms": decision_time - quote_time_ms,
        }
        structure_feature_time_ms = 0
        if self._feature_schema_id == self.STRUCTURE_FEATURE_SCHEMA_ID:
            if structure_record is None:
                raise DatasetBuildError("DATASET_STRUCTURE_SOURCE_MISSING")
            structure = structure_record.payload
            structure_source_ids = structure.get("source_record_ids", [])
            if (
                structure.get("symbol") != trade.symbol
                or structure.get("status") != "COMPLETE"
                or structure.get("decision_time_ms") != decision_time
                or structure.get("received_at_ms", decision_time + 1) > decision_time
                or structure.get("as_of_ms", decision_time + 1) > decision_time
                or not isinstance(structure_source_ids, (list, tuple))
                or tuple(structure_source_ids) != tuple(sorted(set(structure_source_ids)))
                or not set(structure_source_ids).issubset(set(outcome.source_record_ids))
            ):
                raise DatasetBuildError("DATASET_STRUCTURE_SOURCE_INVALID")
            structure_features = structure.get("features")
            if not isinstance(structure_features, Mapping):
                raise DatasetBuildError("DATASET_STRUCTURE_FEATURES_MISSING")
            numeric_feature_names = {
                "atr", "atr_pct", "last_swing_high", "last_swing_low",
                "volume_ratio", "support_distance_atr", "resistance_distance_atr",
            }
            count_feature_names = {"swing_high_count", "swing_low_count"}
            for key, value in structure_features.items():
                base_name = key.rsplit("_", 1)[0] if "_" in key else key
                if base_name in numeric_feature_names:
                    features[key] = _decimal(value, key, optional=True)
                elif base_name in count_feature_names:
                    if value is not None and type(value) is not int:
                        raise DatasetBuildError(f"DATASET_STRUCTURE_COUNT_INVALID_{key.upper()}")
                    features[key] = value
                else:
                    if isinstance(value, float):
                        raise DatasetBuildError(f"DATASET_STRUCTURE_FLOAT_INVALID_{key.upper()}")
                    features[key] = value
            features["structure_long_score"] = _decimal(structure.get("long_score"), "structure_long_score")
            features["structure_short_score"] = _decimal(structure.get("short_score"), "structure_short_score")
            features["structure_deep_confirmation_status"] = structure.get("deep_confirmation_status")
            features["structure_policy_version"] = structure.get("policy_version")
            features["structure_status"] = structure.get("status")
            structure_feature_time_ms = max(
                int(structure.get("as_of_ms", 0)),
                int(structure.get("received_at_ms", 0)),
            )
        try:
            btc_regime = Regime(context.get("btc_regime"))
            broad_regime = Regime(context.get("broad_market_regime"))
            side = Side(decision.get("side"))
        except ValueError as exc:
            raise DatasetBuildError("DATASET_REGIME_OR_SIDE_INVALID") from exc
        feature_as_of_ms = max(
            _record_time_ms(snapshot_record),
            _record_time_ms(context_record),
            int(snapshot.get("exchange_time_ms", 0)),
            quote_time_ms,
            int(ticker.get("close_time_ms", 0)),
            structure_feature_time_ms,
        )
        if feature_as_of_ms > decision_time:
            raise DatasetBuildError("DATASET_FEATURE_AFTER_DECISION")
        sample_id = stable_id("v6-dataset-row", outcome.outcome_id, self._feature_schema_id)
        labels = {
            "net_pnl_usdt": outcome.net_pnl_usdt,
            "net_return_fraction": outcome.net_return_fraction,
            "net_r_multiple": outcome.net_r_multiple,
            "profitable_after_costs": outcome.profitable_after_costs,
            "entry_gross_notional": outcome.entry_gross_notional,
            "planned_stop_risk": outcome.planned_stop_risk,
            "execution_policy_digest": outcome.execution_policy_digest,
            "config_digest": outcome.config_digest,
            "btc_regime": btc_regime.value,
            "broad_market_regime": broad_regime.value,
        }
        lineage_digest = DatasetRow.lineage_digest_for(
            sample_id, self._feature_schema_id, feature_as_of_ms,
            outcome.source_record_ids, outcome.source_digest, features, labels,
        )
        return DatasetRow(
            sample_id=sample_id,
            outcome_id=outcome.outcome_id,
            trade_id=trade.trade_id,
            decision_id=trade.decision_id,
            scan_id=trade.scan_id,
            context_id=trade.context_id,
            symbol=trade.symbol,
            side=side,
            decision_time_ms=decision_time,
            entry_time_ms=trade.entry_time_ms,
            exit_time_ms=trade.exit_time_ms,
            feature_as_of_ms=feature_as_of_ms,
            feature_schema_id=self._feature_schema_id,
            features=features,
            net_pnl_usdt=outcome.net_pnl_usdt,
            net_return_fraction=outcome.net_return_fraction,
            net_r_multiple=outcome.net_r_multiple,
            profitable_after_costs=outcome.profitable_after_costs,
            source_record_ids=outcome.source_record_ids,
            source_digest=outcome.source_digest,
            schema_version=1,
            status=OutcomeStatus.MATURE,
            btc_regime=btc_regime,
            broad_market_regime=broad_regime,
            entry_gross_notional=outcome.entry_gross_notional,
            planned_stop_risk=outcome.planned_stop_risk,
            execution_policy_digest=outcome.execution_policy_digest,
            config_digest=outcome.config_digest,
            row_lineage_digest=lineage_digest,
        )

    @staticmethod
    def _feature_coverage(rows: list[DatasetRow]) -> dict[str, Decimal]:
        if not rows:
            return {}
        keys = sorted({key for row in rows for key in row.features})
        total = Decimal(len(rows))
        return {
            key: Decimal(sum(row.features.get(key) is not None for row in rows)) / total
            for key in keys
        }
