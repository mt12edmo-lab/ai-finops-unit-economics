"""Run deterministic, one-month inference and budget comparisons."""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field, replace
from decimal import Context, Decimal, localcontext
from typing import Literal

from ai_finops.catalog import TIERS, PricingCatalog
from ai_finops.config import (
    FULL_CAP,
    BudgetPolicy,
    ProjectPolicy,
    RequestShape,
    Tier,
    TrafficClass,
    Workload,
)
from ai_finops.ledger import LedgerRecord, Scenario, aggregate_records

ZERO = Decimal(0)
MATH = Context(prec=50)
Trigger = Literal[
    "request_token_ceiling",
    "project_monthly_cap",
    "team_monthly_cap",
    "project_soft_threshold",
    "team_soft_threshold",
]


@dataclass(frozen=True)
class Cohort:
    traffic_class: TrafficClass
    tier: Tier
    requests: int
    shape: RequestShape
    cached_tokens: int = 0


@dataclass(frozen=True)
class GuardrailEvent:
    workload_id: str
    project_id: str
    team_id: str
    traffic_class: TrafficClass
    proposed_tier: Tier
    cache_hit: bool
    triggers: tuple[Trigger, ...]
    requests: int
    degraded_requests: int
    blocked_requests: int


@dataclass(frozen=True)
class ScenarioMetrics:
    demand: int
    served: int
    degraded: int
    monthly_usd: Decimal

    @property
    def blocked(self) -> int:
        return self.demand - self.served

    @property
    def annualized_usd(self) -> Decimal:
        return MATH.multiply(self.monthly_usd, Decimal(12))

    @property
    def usd_per_1000_served(self) -> Decimal | None:
        if self.served == 0:
            return None
        return MATH.divide(MATH.multiply(self.monthly_usd, Decimal(1000)), Decimal(self.served))


@dataclass(frozen=True)
class WorkloadResult:
    workload: Workload
    baseline: ScenarioMetrics
    tiered_cached: ScenarioMetrics
    guarded: ScenarioMetrics


@dataclass(frozen=True)
class BudgetUtilization:
    scope_id: str
    monthly_cap_usd: Decimal
    guarded_spend_usd: Decimal

    @property
    def remaining_usd(self) -> Decimal:
        return MATH.subtract(self.monthly_cap_usd, self.guarded_spend_usd)

    @property
    def utilization_pct(self) -> Decimal | None:
        if self.monthly_cap_usd == 0:
            return None
        return MATH.divide(
            MATH.multiply(self.guarded_spend_usd, Decimal(100)), self.monthly_cap_usd
        )


@dataclass(frozen=True)
class SimulationResult:
    catalog: PricingCatalog
    workloads: tuple[WorkloadResult, ...]
    baseline: ScenarioMetrics
    tiered_cached: ScenarioMetrics
    guarded: ScenarioMetrics
    ledger: tuple[LedgerRecord, ...]
    events: tuple[GuardrailEvent, ...]
    project_budgets: tuple[BudgetUtilization, ...] = ()
    team_budgets: tuple[BudgetUtilization, ...] = ()


@dataclass
class BudgetState:
    policy: BudgetPolicy
    project_spend: dict[str, Decimal] = field(default_factory=dict)
    team_spend: dict[str, Decimal] = field(default_factory=dict)

    def remaining(self, project_id: str, fraction: Decimal = FULL_CAP) -> tuple[Decimal, Decimal]:
        project = self.policy.projects[project_id]
        team = self.policy.teams[project.team_id]
        return (
            project.monthly_cap_usd * fraction - self.project_spend.get(project_id, ZERO),
            team.monthly_cap_usd * fraction - self.team_spend.get(project.team_id, ZERO),
        )

    def admit(
        self, project_id: str, requests: int, cost: Decimal, fraction: Decimal = FULL_CAP
    ) -> int:
        if not cost:
            return requests
        remaining = max(ZERO, min(self.remaining(project_id, min(fraction, FULL_CAP))))
        served = requests if remaining >= cost * requests else int(remaining // cost)
        spend = served * cost
        team_id = self.policy.projects[project_id].team_id
        self.project_spend[project_id] = self.project_spend.get(project_id, ZERO) + spend
        self.team_spend[team_id] = self.team_spend.get(team_id, ZERO) + spend
        return served

    def budget_triggers(
        self, project_id: str, next_cost: Decimal, fraction: Decimal = FULL_CAP
    ) -> tuple[Trigger, ...]:
        project, team = self.remaining(project_id)
        soft_project, soft_team = self.remaining(project_id, fraction)
        triggers: list[Trigger] = []
        if project < next_cost:
            triggers.append("project_monthly_cap")
        elif soft_project < next_cost:
            triggers.append("project_soft_threshold")
        if team < next_cost:
            triggers.append("team_monthly_cap")
        elif soft_team < next_cost:
            triggers.append("team_soft_threshold")
        return tuple(triggers)

    def project_budgets(self) -> tuple[BudgetUtilization, ...]:
        return tuple(
            BudgetUtilization(
                scope_id, project.monthly_cap_usd, self.project_spend.get(scope_id, ZERO)
            )
            for scope_id, project in sorted(self.policy.projects.items())
        )

    def team_budgets(self) -> tuple[BudgetUtilization, ...]:
        return tuple(
            BudgetUtilization(scope_id, team.monthly_cap_usd, self.team_spend.get(scope_id, ZERO))
            for scope_id, team in sorted(self.policy.teams.items())
        )


def savings_pct(baseline: Decimal, comparison: Decimal) -> Decimal | None:
    if baseline == 0:
        return None
    return MATH.divide(MATH.multiply(MATH.subtract(baseline, comparison), Decimal(100)), baseline)


def allocate(workload: Workload, *, optimized: bool) -> Iterator[Cohort]:
    routine = int(workload.monthly_requests * workload.routine_share)
    groups: tuple[tuple[TrafficClass, int, RequestShape], ...] = (
        ("complex", workload.monthly_requests - routine, workload.complex),
        ("routine", routine, workload.routine),
    )
    for traffic, count, shape in groups:
        balanced = fast = 0
        if optimized and traffic == "routine":
            balanced = int(count * workload.routing.balanced_share_of_routine)
            fast = int(count * workload.routing.fast_mini_share_of_routine)
        for tier, volume in zip(TIERS, (count - balanced - fast, balanced, fast), strict=True):
            if not volume:
                continue
            cached_tokens = 0
            hits = 0
            if optimized:
                cached_tokens = int(shape.input_tokens * workload.cache.input_share_reused_on_hit)
                hits = int(volume * workload.cache.hit_rate) if cached_tokens else 0
            if hits:
                yield Cohort(traffic, tier, hits, shape, cached_tokens)
            if volume > hits:
                yield Cohort(traffic, tier, volume - hits, shape)


def cohort_cost(catalog: PricingCatalog, workload: Workload, cohort: Cohort) -> Decimal:
    return catalog.rate(workload.provider, cohort.tier).request_cost(
        cohort.shape.input_tokens,
        cohort.shape.output_tokens,
        cohort.cached_tokens,
        workload.cache.cached_token_discount,
    )


def record(
    catalog: PricingCatalog,
    policy: BudgetPolicy,
    workload: Workload,
    cohort: Cohort,
    scenario: Scenario,
    cost: Decimal,
    *,
    fallback: bool = False,
) -> LedgerRecord:
    team_id = policy.projects[workload.project_id].team_id
    return LedgerRecord.model_validate(
        {
            "scenario": scenario,
            "pricing_effective_date": catalog.effective_date,
            "workload_id": workload.workload_id,
            "project_id": workload.project_id,
            "team_id": team_id,
            "cost_center": policy.teams[team_id].cost_center,
            "gen_ai.system": workload.provider,
            "gen_ai.provider.name": workload.provider,
            "gen_ai.request.model": catalog.rate(workload.provider, cohort.tier).model_id,
            "tier": cohort.tier,
            "traffic_class": cohort.traffic_class,
            "requests": cohort.requests,
            "gen_ai.usage.input_tokens": cohort.requests * cohort.shape.input_tokens,
            "gen_ai.usage.output_tokens": cohort.requests * cohort.shape.output_tokens,
            "gen_ai.usage.cache_read.input_tokens": cohort.requests * cohort.cached_tokens,
            "estimated_cost_usd": cohort.requests * cost,
            "budget_fallback": fallback,
        }
    )


def fallback_quote(
    catalog: PricingCatalog,
    project: ProjectPolicy,
    workload: Workload,
    cohort: Cohort,
    cost: Decimal,
) -> tuple[Cohort, Decimal] | None:
    if (
        project.on_budget_breach != "degrade_to_mini"
        or cohort.tier == "fast_mini"
        or (cohort.traffic_class == "complex" and not project.allow_complex_fallback)
    ):
        return None
    # Assume a model switch misses the target model's cache.
    fallback = replace(cohort, tier="fast_mini", cached_tokens=0)
    fallback_cost = cohort_cost(catalog, workload, fallback)
    return (fallback, fallback_cost) if fallback_cost < cost else None


def enforce(
    catalog: PricingCatalog,
    budget: BudgetState,
    workload: Workload,
    cohort: Cohort,
    cost: Decimal,
    guarded: list[LedgerRecord],
) -> GuardrailEvent | None:
    project = budget.policy.projects[workload.project_id]
    degraded = 0
    if cohort.shape.input_tokens + cohort.shape.output_tokens > project.max_tokens_per_request:
        triggers: tuple[Trigger, ...] = ("request_token_ceiling",)
        attempted = cohort.requests
    else:
        quote = fallback_quote(catalog, project, workload, cohort, cost)
        threshold = project.degrade_at_fraction if quote is not None else FULL_CAP
        served = budget.admit(workload.project_id, cohort.requests, cost, threshold)
        if served:
            guarded.append(
                record(
                    catalog,
                    budget.policy,
                    workload,
                    replace(cohort, requests=served),
                    "guarded",
                    cost,
                )
            )
        attempted = cohort.requests - served
        if not attempted:
            return None
        triggers = budget.budget_triggers(workload.project_id, cost, threshold)
        if quote is not None:
            fallback, fallback_cost = quote
            degraded = budget.admit(workload.project_id, attempted, fallback_cost)
            if degraded:
                guarded.append(
                    record(
                        catalog,
                        budget.policy,
                        workload,
                        replace(fallback, requests=degraded),
                        "guarded",
                        fallback_cost,
                        fallback=True,
                    )
                )
    return GuardrailEvent(
        workload.workload_id,
        workload.project_id,
        project.team_id,
        cohort.traffic_class,
        cohort.tier,
        cohort.cached_tokens > 0,
        triggers,
        attempted,
        degraded,
        attempted - degraded,
    )


def summarize(demand: int, records: Sequence[LedgerRecord]) -> ScenarioMetrics:
    return ScenarioMetrics(
        demand=demand,
        served=sum(row.requests for row in records),
        degraded=sum(row.requests for row in records if row.budget_fallback),
        monthly_usd=sum((row.estimated_cost_usd for row in records), ZERO),
    )


def simulate(
    catalog: PricingCatalog, policy: BudgetPolicy, workloads: Sequence[Workload]
) -> SimulationResult:
    if not workloads:
        raise ValueError("provide at least one workload")
    if len({item.workload_id for item in workloads}) != len(workloads):
        raise ValueError("workload IDs must be unique in a simulation")
    unknown = sorted({item.project_id for item in workloads} - policy.projects.keys())
    if unknown:
        raise ValueError(f"workloads reference projects missing from policy: {', '.join(unknown)}")

    with localcontext(MATH):
        budget = BudgetState(policy)
        results: list[WorkloadResult] = []
        events: list[GuardrailEvent] = []
        all_records: dict[Scenario, list[LedgerRecord]] = {
            "baseline": [],
            "tiered_cached": [],
            "guarded": [],
        }
        for workload in sorted(workloads, key=lambda item: item.workload_id):
            baseline = [
                record(
                    catalog,
                    policy,
                    workload,
                    cohort,
                    "baseline",
                    cohort_cost(catalog, workload, cohort),
                )
                for cohort in allocate(workload, optimized=False)
            ]
            tiered_cached: list[LedgerRecord] = []
            guarded: list[LedgerRecord] = []
            for cohort in allocate(workload, optimized=True):
                cost = cohort_cost(catalog, workload, cohort)
                tiered_cached.append(
                    record(catalog, policy, workload, cohort, "tiered_cached", cost)
                )
                event = enforce(catalog, budget, workload, cohort, cost, guarded)
                if event:
                    events.append(event)
            guarded = aggregate_records(guarded)
            all_records["baseline"].extend(baseline)
            all_records["tiered_cached"].extend(tiered_cached)
            all_records["guarded"].extend(guarded)
            demand = workload.monthly_requests
            results.append(
                WorkloadResult(
                    workload,
                    summarize(demand, baseline),
                    summarize(demand, tiered_cached),
                    summarize(demand, guarded),
                )
            )

        total_demand = sum(item.monthly_requests for item in workloads)
        return SimulationResult(
            catalog=catalog,
            workloads=tuple(results),
            baseline=summarize(total_demand, all_records["baseline"]),
            tiered_cached=summarize(total_demand, all_records["tiered_cached"]),
            guarded=summarize(total_demand, all_records["guarded"]),
            ledger=tuple(row for rows in all_records.values() for row in rows),
            events=tuple(events),
            project_budgets=budget.project_budgets(),
            team_budgets=budget.team_budgets(),
        )
