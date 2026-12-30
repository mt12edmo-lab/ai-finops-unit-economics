from collections import Counter
from decimal import Decimal

import pytest

from ai_finops.simulator import savings_pct, simulate


def test_tiering_cache_and_cost_math(catalog, make_policy, make_workload):
    result = simulate(catalog, make_policy(), [make_workload()])
    assert result.baseline.monthly_usd == Decimal("0.27")
    assert result.tiered_cached.monthly_usd == Decimal("0.13545")
    assert result.guarded == result.tiered_cached
    assert result.baseline.annualized_usd == Decimal("3.24")
    assert result.tiered_cached.usd_per_1000_served == Decimal("1.3545")
    assert savings_pct(result.baseline.monthly_usd, result.tiered_cached.monthly_usd).quantize(
        Decimal(".01")
    ) == Decimal("49.83")
    assert not result.events
    baseline = [row for row in result.ledger if row.scenario == "baseline"]
    assert {row.tier for row in baseline} == {"frontier"}
    assert all(row.cached_input_tokens == 0 for row in baseline)
    optimized = [row for row in result.ledger if row.scenario == "tiered_cached"]
    tiers = Counter()
    for row in optimized:
        tiers[row.tier] += row.requests
    assert tiers == {"frontier": 40, "balanced": 40, "fast_mini": 20}
    assert sum(row.cached_input_tokens for row in optimized) == 30_000
    assert sum(row.input_tokens for row in optimized) == 120_000
    assert sum(row.output_tokens for row in optimized) == 12_000


def test_fractional_allocations_conserve_small_workload(catalog, make_policy, make_workload):
    result = simulate(catalog, make_policy(), [make_workload(monthly_requests=5)])
    rows = [row for row in result.ledger if row.scenario == "tiered_cached"]
    assert sum(row.requests for row in rows) == 5
    assert sum(row.requests for row in rows if row.traffic_class == "complex") == 1
    assert sum(row.requests for row in rows if row.tier == "balanced") == 2
    assert sum(row.cached_input_tokens for row in rows) == 500


def test_cap_equality_and_both_breach_triggers(catalog, make_policy, uncached_frontier):
    result = simulate(
        catalog, make_policy(project_cap=".0045", team_cap=".0045"), [uncached_frontier()]
    )
    assert result.guarded.monthly_usd == Decimal(".0045")
    assert result.guarded.served == 2
    assert result.guarded.blocked == 2
    assert result.guarded.usd_per_1000_served == Decimal("2.25")
    assert result.events[0].triggers == ("project_monthly_cap", "team_monthly_cap")
    assert result.events[0].degraded_requests == 0
    assert result.events[0].blocked_requests == 2
    assert result.baseline.served == result.tiered_cached.served == 4


def test_shared_team_cap_and_input_order_independence(catalog, make_policy, uncached_frontier):
    first = uncached_frontier()
    second = uncached_frontier(workload_id="bravo", project_id="project-b")
    policy = make_policy(team_cap=".01125")
    result = simulate(catalog, policy, [second, first])
    assert simulate(catalog, policy, [first, second]) == result
    assert [item.guarded.served for item in result.workloads] == [4, 1]
    assert result.guarded.monthly_usd == Decimal(".01125")
    assert result.events[0].triggers == ("team_monthly_cap",)
    first_budget, second_budget = result.project_budgets
    assert first_budget.guarded_spend_usd == Decimal(".009")
    assert second_budget.scope_id == "project-b"
    assert second_budget.guarded_spend_usd == Decimal(".00225")
    assert second_budget.remaining_usd == Decimal("999.99775")
    assert second_budget.utilization_pct == Decimal(".000225")
    (team_budget,) = result.team_budgets
    assert team_budget.scope_id == "team-a"
    assert team_budget.guarded_spend_usd == result.guarded.monthly_usd
    assert team_budget.remaining_usd == 0
    assert team_budget.utilization_pct == 100


def test_shared_project_cap(catalog, make_policy, uncached_frontier):
    result = simulate(
        catalog,
        make_policy(project_cap=".009"),
        [uncached_frontier(), uncached_frontier(workload_id="bravo")],
    )
    assert [item.guarded.served for item in result.workloads] == [4, 0]
    assert result.events[0].triggers == ("project_monthly_cap",)


@pytest.mark.parametrize("ceiling, served", [(1100, 4), (1099, 0)])
def test_token_ceiling_counts_all_tokens_and_cannot_be_bypassed(
    catalog, make_policy, uncached_frontier, ceiling, served
):
    workload = uncached_frontier(
        cache={
            "hit_rate": "1",
            "input_share_reused_on_hit": "1",
        }
    )
    result = simulate(
        catalog,
        make_policy(ceiling=ceiling, on_budget_breach="degrade_to_mini", degrade_at_fraction=".5"),
        [workload],
    )
    assert result.guarded.served == served
    assert result.guarded.degraded == 0
    if served == 0:
        assert result.guarded.usd_per_1000_served is None
        assert result.events[0].triggers == ("request_token_ceiling",)
        assert not [row for row in result.ledger if row.scenario == "guarded"]


def test_fallback_uses_target_miss_cost_and_respects_both_caps(
    catalog, make_policy, uncached_frontier
):
    workload = uncached_frontier(
        cache={
            "hit_rate": "1",
            "input_share_reused_on_hit": "1",
        }
    )
    policy = make_policy(project_cap=".0013", team_cap=".0013", on_budget_breach="degrade_to_mini")
    result = simulate(catalog, policy, [workload])
    assert result.guarded.served == 2
    assert result.guarded.degraded == 1
    assert result.guarded.blocked == 2
    assert result.guarded.monthly_usd == Decimal(".001215")
    (fallback,) = [row for row in result.ledger if row.budget_fallback]
    assert fallback.tier == "fast_mini"
    assert fallback.cached_input_tokens == 0
    assert fallback.estimated_cost_usd == Decimal(".00009")


@pytest.mark.parametrize("allow, served", [(False, 0), (True, 2)])
def test_complex_requires_explicit_fallback(catalog, make_policy, uncached_frontier, allow, served):
    result = simulate(
        catalog,
        make_policy(
            project_cap=".00036", on_budget_breach="degrade_to_mini", allow_complex_fallback=allow
        ),
        [uncached_frontier(routine_share="0")],
    )
    assert result.guarded.served == served
    assert result.guarded.degraded == served


def test_fallback_never_costs_more_than_rejected_cached_route(
    catalog, make_policy, uncached_frontier
):
    workload = uncached_frontier(
        routine={"input_tokens": 1000, "output_tokens": 0},
        cache={"hit_rate": "1", "input_share_reused_on_hit": "1", "cached_token_discount": ".98"},
    )
    result = simulate(
        catalog, make_policy(project_cap=".000024", on_budget_breach="degrade_to_mini"), [workload]
    )
    assert result.guarded.served == 0
    assert result.guarded.degraded == 0


def test_zero_cost_usage_can_fit_into_zero_caps(catalog, make_policy, uncached_frontier):
    workload = uncached_frontier(
        routine={"input_tokens": 1000, "output_tokens": 0},
        cache={"hit_rate": "1", "input_share_reused_on_hit": "1", "cached_token_discount": "1"},
    )
    result = simulate(
        catalog,
        make_policy(
            project_cap="0",
            team_cap="0",
            on_budget_breach="degrade_to_mini",
            degrade_at_fraction=".5",
        ),
        [workload],
    )
    assert result.guarded.served == 4
    assert result.guarded.monthly_usd == 0
    assert not result.events
    assert savings_pct(Decimal(0), Decimal(0)) is None
    for budget in (*result.project_budgets, *result.team_budgets):
        assert budget.monthly_cap_usd == budget.remaining_usd == budget.guarded_spend_usd == 0
        assert budget.utilization_pct is None


@pytest.mark.parametrize(
    "project_cap, team_cap, triggers",
    [
        (".09", ".20", ("project_soft_threshold",)),
        (".20", ".09", ("team_soft_threshold",)),
        (".09", ".09", ("project_soft_threshold", "team_soft_threshold")),
    ],
)
def test_soft_threshold_preserves_throughput(
    catalog, make_policy, uncached_frontier, project_cap, team_cap, triggers
):
    workload = uncached_frontier(monthly_requests=100)
    params = {
        "project_cap": project_cap,
        "team_cap": team_cap,
        "on_budget_breach": "degrade_to_mini",
    }
    hard = simulate(catalog, make_policy(**params), [workload])
    soft = simulate(catalog, make_policy(**params, degrade_at_fraction=".5"), [workload])
    assert hard.guarded.served == 40
    assert soft.guarded.served == 100
    assert soft.guarded.degraded == 80
    assert soft.guarded.monthly_usd == Decimal(".0522")
    (event,) = soft.events
    assert event.triggers == triggers
    assert event.requests == event.degraded_requests == 80
    assert event.blocked_requests == 0


def test_soft_fallback_is_limited_by_both_hard_caps(catalog, make_policy, uncached_frontier):
    policy = make_policy(
        project_cap=".0234",
        team_cap=".0234",
        on_budget_breach="degrade_to_mini",
        degrade_at_fraction=".5",
    )
    result = simulate(catalog, policy, [uncached_frontier(monthly_requests=200)])
    assert result.guarded.served == 140
    assert result.guarded.degraded == 135
    assert result.guarded.blocked == 60
    assert result.guarded.monthly_usd == Decimal(".0234")
    assert result.project_budgets[0].remaining_usd == result.team_budgets[0].remaining_usd == 0


def test_soft_threshold_keeps_a_cheaper_cached_route(catalog, make_policy, uncached_frontier):
    workload = uncached_frontier(
        routine={"input_tokens": 1000, "output_tokens": 0},
        cache={"hit_rate": "1", "input_share_reused_on_hit": "1", "cached_token_discount": ".98"},
    )
    policy = make_policy(
        project_cap=".0001",
        on_budget_breach="degrade_to_mini",
        degrade_at_fraction=".4",
    )
    result = simulate(catalog, policy, [workload])
    assert result.guarded.served == 4
    assert result.guarded.degraded == 0
    assert not result.events


def test_fallback_ledger_merges_matching_admissions(catalog, make_policy, uncached_frontier):
    workload = uncached_frontier(
        monthly_requests=100,
        cache={"hit_rate": ".5", "input_share_reused_on_hit": "1"},
    )
    policy = make_policy(
        project_cap=".05",
        on_budget_breach="degrade_to_mini",
        degrade_at_fraction=".1",
    )
    result = simulate(catalog, policy, [workload])
    assert [event.degraded_requests for event in result.events] == [46, 50]
    (fallback,) = [row for row in result.ledger if row.budget_fallback]
    assert fallback.requests == result.guarded.degraded == 96
    assert fallback.input_tokens == 96_000
    assert fallback.output_tokens == 9_600
    assert fallback.cached_input_tokens == 0
    assert fallback.estimated_cost_usd == Decimal(".00864")
    assert sum(row.estimated_cost_usd for row in result.ledger if row.scenario == "guarded") == (
        result.guarded.monthly_usd
    )


def test_invalid_workload_set(catalog, make_policy, make_workload):
    for workloads, error in (
        ([], "at least one workload"),
        ([make_workload()] * 2, "must be unique"),
        ([make_workload(project_id="missing")], "projects missing from policy"),
    ):
        with pytest.raises(ValueError, match=error):
            simulate(catalog, make_policy(), workloads)
