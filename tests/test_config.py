from decimal import Decimal
from pathlib import Path
import tomllib

import pytest

from nbot.config import AppConfig, ConfigurationError, DecisionConfig, PaperConfig


def test_defaults_match_frozen_research_baseline():
    config = AppConfig()
    assert config.paper.starting_equity_usdt == Decimal("20000")
    assert config.paper.reset_enabled is True
    assert config.paper.reset_threshold_fraction == Decimal("0.70")
    assert config.paper.taker_fee_fraction == Decimal("0.0005")
    assert config.paper.adverse_slippage_fraction == Decimal("0.0002")
    assert config.paper.per_trade_risk_fraction == Decimal("0.001")
    assert config.paper.aggregate_open_risk_fraction == Decimal("0.01")
    assert config.paper.starting_equity_usdt * config.paper.aggregate_open_risk_fraction == Decimal("200")
    assert config.paper.max_gross_leverage == Decimal("1.0")
    assert config.paper.max_concurrent_positions == 20
    assert config.paper.max_entry_deviation_fraction == Decimal("0.0025")
    assert config.paper.max_position_notional_usdt == Decimal("20000")
    assert config.paper.max_trade_risk_usdt == Decimal("10")
    assert config.market.max_active_stream_symbols == 20
    assert config.decision.max_shortlist_symbols == 20


def test_mapping_loads_typed_groups():
    config = AppConfig.from_mapping({
        "decision": {"max_shortlist_symbols": 12},
        "paper": {"starting_equity_usdt": "25000"},
    })
    assert config.decision.max_shortlist_symbols == 12
    assert config.paper.starting_equity_usdt == Decimal("25000")


@pytest.mark.parametrize("raw", [
    {"unexpected": {}},
    {"market": {"api_key": "not-allowed"}},
    {"paper": {"live_trading": True}},
])
def test_unknown_or_authority_settings_fail_closed(raw):
    with pytest.raises(ConfigurationError):
        AppConfig.from_mapping(raw)


@pytest.mark.parametrize("value", [-1, 21])
def test_shortlist_limit_cannot_exceed_twenty(value):
    with pytest.raises(ConfigurationError):
        DecisionConfig(max_shortlist_symbols=value)


def test_risk_policy_cannot_be_relaxed_above_frozen_baseline():
    with pytest.raises(ConfigurationError):
        PaperConfig(per_trade_risk_fraction=Decimal("0.003"))
    with pytest.raises(ConfigurationError):
        PaperConfig(aggregate_open_risk_fraction=Decimal("0.011"))
    with pytest.raises(ConfigurationError):
        PaperConfig(max_gross_leverage=Decimal("1.1"))


def test_paper_entry_deviation_guard_has_a_strict_one_percent_ceiling():
    with pytest.raises(ConfigurationError):
        PaperConfig(max_entry_deviation_fraction=Decimal("0.0101"))
    with pytest.raises(ConfigurationError):
        PaperConfig(max_entry_deviation_fraction=Decimal("-0.0001"))


def test_position_notional_and_absolute_risk_caps_must_be_positive():
    with pytest.raises(ConfigurationError):
        PaperConfig(max_position_notional_usdt=Decimal("0"))
    with pytest.raises(ConfigurationError):
        PaperConfig(max_trade_risk_usdt=Decimal("-1"))


def test_float_money_or_risk_values_are_rejected():
    with pytest.raises(ConfigurationError):
        PaperConfig(starting_equity_usdt=10000.10)


def test_configuration_digest_is_stable_and_sensitive_to_changes():
    first = AppConfig()
    second = AppConfig.from_mapping({})
    changed = AppConfig.from_mapping({"decision": {"max_shortlist_symbols": 10}})
    assert first.digest() == second.digest()
    assert first.digest() != changed.digest()
    assert len(first.digest()) == 64


@pytest.mark.parametrize("kwargs", [
    {"max_concurrent_positions": 21},
    {"max_concurrent_positions": True},
])
def test_paper_position_limit_and_integer_types_are_enforced(kwargs):
    with pytest.raises(ConfigurationError):
        PaperConfig(**kwargs)


def test_market_interval_list_and_integer_types_are_strict():
    from nbot.config import MarketConfig

    with pytest.raises(ConfigurationError):
        MarketConfig(candle_intervals="1m")
    with pytest.raises(ConfigurationError):
        MarketConfig(max_active_stream_symbols=True)


def test_observation_cadence_defaults_to_ten_minutes_and_uses_five_minute_boundaries():
    from nbot.config import ScanConfig

    assert AppConfig().scan.interval_seconds == 600
    assert ScanConfig(interval_seconds=300).interval_seconds == 300
    assert ScanConfig(interval_seconds=900).interval_seconds == 900


@pytest.mark.parametrize("interval", [1, 60, 299, 301, 601, 899])
def test_observation_cadence_must_be_a_multiple_of_five_minutes(interval):
    from nbot.config import ScanConfig

    with pytest.raises(ConfigurationError):
        ScanConfig(interval_seconds=interval)


def test_installer_example_config_uses_the_validated_75_percent_coverage_policy():
    example_path = Path(__file__).parents[1] / "config" / "nbot.example.toml"
    raw = tomllib.loads(example_path.read_text(encoding="utf-8"))
    config = AppConfig.from_mapping({"scan": raw["scan"], "paper": raw["paper"]})
    assert config.scan.minimum_coverage_fraction == Decimal("0.75")
    assert config.paper.max_concurrent_positions == 20
    assert config.paper.max_entry_deviation_fraction == Decimal("0.0025")
    assert config.paper.max_position_notional_usdt == Decimal("20000")
    assert config.paper.max_trade_risk_usdt == Decimal("10")
    assert config.paper.per_trade_risk_fraction == Decimal("0.001")


def test_legacy_five_slot_digest_ignores_only_new_entry_controls():
    twenty_slots = AppConfig()
    five_slots = AppConfig.from_mapping({
        "paper": {"max_concurrent_positions": 5},
    })
    changed_risk = AppConfig.from_mapping({
        "paper": {
            "max_concurrent_positions": 20,
            "starting_equity_usdt": "12000",
        },
    })
    assert twenty_slots.legacy_five_slot_paper_digest() == five_slots.legacy_five_slot_paper_digest()
    assert (
        twenty_slots.legacy_five_slot_paper_digest()
        != changed_risk.legacy_five_slot_paper_digest()
    )
