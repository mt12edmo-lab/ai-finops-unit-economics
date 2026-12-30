"""Strict input schemas for the synthetic workloads and budget policy."""

from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints, model_validator
from yaml.constructor import ConstructorError

Identifier = Annotated[
    str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,127}$", strict=True)
]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=150)]
PricingLabel = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)
]
Fraction = Annotated[Decimal, Field(ge=0, le=1, decimal_places=6)]
DegradationFraction = Annotated[Decimal, Field(gt=0, le=1, decimal_places=6)]
FULL_CAP = Decimal(1)
Money = Annotated[Decimal, Field(ge=0, max_digits=15, decimal_places=6)]
InputTokens = Annotated[int, Field(strict=True, ge=1, le=200_000)]
OutputTokens = Annotated[int, Field(strict=True, ge=0, le=200_000)]
PositiveInt = Annotated[int, Field(strict=True, gt=0)]

Provider = Literal["aws.bedrock", "azure.ai.openai", "gcp.vertex_ai"]
Tier = Literal["frontier", "balanced", "fast_mini"]
TrafficClass = Literal["routine", "complex"]
Action = Literal["fail_closed", "degrade_to_mini"]


class Spec(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class RequestShape(Spec):
    input_tokens: InputTokens
    output_tokens: OutputTokens


class Routing(Spec):
    balanced_share_of_routine: Fraction
    fast_mini_share_of_routine: Fraction

    @model_validator(mode="after")
    def shares_fit(self) -> Self:
        if self.balanced_share_of_routine + self.fast_mini_share_of_routine > 1:
            raise ValueError("routine tier shares must sum to at most 1")
        return self


class Cache(Spec):
    hit_rate: Fraction
    input_share_reused_on_hit: Fraction
    cached_token_discount: Fraction | None = None


class Workload(Spec):
    workload_id: Identifier
    name: Label
    project_id: Identifier
    provider: Provider
    monthly_requests: Annotated[int, Field(strict=True, gt=0, le=10**9)]
    routine_share: Fraction
    routine: RequestShape
    complex: RequestShape
    routing: Routing
    cache: Cache


class TeamPolicy(Spec):
    cost_center: Identifier
    monthly_cap_usd: Money


class ProjectPolicy(Spec):
    team_id: Identifier
    monthly_cap_usd: Money
    max_tokens_per_request: PositiveInt
    requests_per_minute: PositiveInt
    on_budget_breach: Action = "fail_closed"
    allow_complex_fallback: StrictBool = False
    degrade_at_fraction: DegradationFraction = FULL_CAP

    @model_validator(mode="after")
    def validate_fallback(self) -> Self:
        if self.on_budget_breach == "fail_closed":
            if self.allow_complex_fallback:
                raise ValueError(
                    "allow_complex_fallback requires on_budget_breach: degrade_to_mini"
                )
            if self.degrade_at_fraction < FULL_CAP:
                raise ValueError(
                    "degrade_at_fraction below 1 requires on_budget_breach: degrade_to_mini"
                )
        return self


class BudgetPolicy(Spec):
    version: Annotated[int, Field(strict=True, ge=1, le=1)]
    teams: Annotated[dict[Identifier, TeamPolicy], Field(min_length=1)]
    projects: Annotated[dict[Identifier, ProjectPolicy], Field(min_length=1)]

    @model_validator(mode="after")
    def validate_team_links(self) -> Self:
        missing = sorted(
            {project.team_id for project in self.projects.values()} - self.teams.keys()
        )
        if missing:
            raise ValueError(f"unknown team IDs: {', '.join(missing)}")
        return self


class UniqueKeyLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        self.flatten_mapping(node)
        mapping = super().construct_mapping(node, deep=deep)
        if len(mapping) != len(node.value):
            raise ConstructorError(None, None, "duplicate YAML mapping key", node.start_mark)
        return mapping


def parse_yaml(contents: str):
    return yaml.load(contents, Loader=UniqueKeyLoader)


def read_yaml(path: Path):
    return parse_yaml(path.read_text(encoding="utf-8"))
