from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError
from yaml.constructor import ConstructorError

from ai_finops.catalog import PROVIDERS, TIERS, PricingCatalog, load_catalog
from ai_finops.config import BudgetPolicy


def test_default_catalog(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    catalog = load_catalog()
    assert catalog.effective_date == date(2026, 12, 29)
    assert "reference snapshots" in catalog.disclaimer
    assert set(catalog.providers) == set(PROVIDERS)
    assert all(set(provider.tiers) == set(TIERS) for provider in catalog.providers.values())
    assert catalog.rate("aws.bedrock", "frontier").input_per_million == Decimal("5")
    assert catalog.rate("gcp.vertex_ai", "fast_mini").output_per_million == Decimal("0.40")


def test_cost_uses_cache_rate_only_for_cached_input(catalog):
    rate = catalog.rate("azure.ai.openai", "frontier")
    assert rate.request_cost(1000, 100) == Decimal("0.00225")
    assert rate.request_cost(1000, 100, 500) == Decimal("0.0016875")
    assert rate.request_cost(1000, 100, 500, Decimal("0.50")) == Decimal("0.0019375")
    assert rate.request_cost(1000, 100, 1000, Decimal("1")) == Decimal("0.001")
    assert rate.request_cost(1000, 0, 1000, Decimal("0")) == Decimal("0.00125")


@pytest.mark.parametrize("tokens", [(10, 1, 11), (10, -1, 1), (10, 1, -1), (-1, 0, 0)])
def test_cost_rejects_invalid_token_counts(catalog, tokens):
    with pytest.raises(ValueError, match="invalid token counts"):
        catalog.rate("azure.ai.openai", "frontier").request_cost(*tokens)


def test_catalog_rejects_incomplete_tiers_and_cache_premium(catalog):
    payload = catalog.model_dump()
    del payload["providers"]["aws.bedrock"]["tiers"]["frontier"]
    with pytest.raises(ValidationError, match="each provider requires"):
        PricingCatalog.model_validate(payload)
    payload = catalog.model_dump()
    payload["providers"]["aws.bedrock"]["tiers"]["frontier"]["cached_input_per_million"] = "6"
    with pytest.raises(ValidationError, match="cannot exceed"):
        PricingCatalog.model_validate(payload)


def test_catalog_override_and_duplicate_key_rejection(tmp_path, catalog):
    from yaml import safe_dump

    file = tmp_path / "catalog.yaml"
    payload = catalog.model_dump(mode="json")
    payload["effective_date"] = "2025-12-01"
    file.write_text(safe_dump(payload), encoding="utf-8")
    assert load_catalog(file).effective_date == date(2025, 12, 1)
    file.write_text(file.read_text(encoding="utf-8") + "currency: USD\n", encoding="utf-8")
    with pytest.raises(ConstructorError, match="duplicate YAML mapping key"):
        load_catalog(file)


def test_invalid_policy_and_workload(make_policy, make_workload):
    with pytest.raises(ValidationError):
        make_policy(team_cap="-1")
    with pytest.raises(ValidationError):
        make_policy(ceiling=0)
    payload = make_policy().model_dump()
    payload["projects"]["project-a"]["team_id"] = "unknown"
    with pytest.raises(ValidationError, match="unknown team IDs: unknown"):
        BudgetPolicy.model_validate(payload)
    with pytest.raises(ValidationError, match="routine tier shares"):
        make_workload(
            routing={"balanced_share_of_routine": ".7", "fast_mini_share_of_routine": ".4"}
        )
    with pytest.raises(ValidationError):
        make_workload(cache={"hit_rate": "1.2", "input_share_reused_on_hit": "0.5"})


@pytest.mark.parametrize("version", [True, False, 1.0, "1", 2])
def test_policy_version_must_be_integer_one(make_policy, version):
    with pytest.raises(ValidationError, match="version"):
        BudgetPolicy.model_validate({**make_policy().model_dump(), "version": version})


@pytest.mark.parametrize(
    "updates, error",
    [
        ({"allow_complex_fallback": True}, "allow_complex_fallback requires"),
        ({"allow_complex_fallback": "true"}, "allow_complex_fallback"),
        ({"degrade_at_fraction": "0.80"}, "degrade_at_fraction below 1 requires"),
        (
            {"on_budget_breach": "degrade_to_mini", "degrade_at_fraction": "0"},
            "degrade_at_fraction",
        ),
        (
            {"on_budget_breach": "degrade_to_mini", "degrade_at_fraction": "1.01"},
            "degrade_at_fraction",
        ),
    ],
)
def test_policy_rejects_invalid_fallback_settings(make_policy, updates, error):
    with pytest.raises(ValidationError, match=error):
        make_policy(**updates)


def test_catalog_accepts_longer_pricing_descriptions(catalog):
    payload = catalog.model_dump()
    payload["disclaimer"] = "Reference rates. " * 12
    payload["providers"]["aws.bedrock"]["rate_scope"] = "On-demand text rates. " * 10
    PricingCatalog.model_validate(payload)
