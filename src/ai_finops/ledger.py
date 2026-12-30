"""Validate and export aggregated chargeback records in JSON and CSV."""

import csv
import json
from collections.abc import Iterable
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import Field, StrictBool, field_serializer, model_validator

from ai_finops.config import Identifier, PositiveInt, Provider, Spec, Tier, TrafficClass

Scenario = Literal["baseline", "tiered_cached", "guarded"]
TokenCount = Annotated[int, Field(strict=True, ge=0)]
Cost = Annotated[Decimal, Field(ge=0)]


class LedgerRecord(Spec):
    scenario: Scenario
    pricing_effective_date: date
    workload_id: Identifier
    team_id: Identifier
    project_id: Identifier
    cost_center: Identifier
    provider: Provider = Field(alias="gen_ai.provider.name")
    system: Provider = Field(alias="gen_ai.system")
    model: Identifier = Field(alias="gen_ai.request.model")
    tier: Tier
    traffic_class: TrafficClass
    requests: PositiveInt
    input_tokens: TokenCount = Field(alias="gen_ai.usage.input_tokens")
    output_tokens: TokenCount = Field(alias="gen_ai.usage.output_tokens")
    cached_input_tokens: TokenCount = Field(alias="gen_ai.usage.cache_read.input_tokens")
    estimated_cost_usd: Cost
    budget_fallback: StrictBool = False

    @model_validator(mode="after")
    def validate_usage(self) -> Self:
        if self.system != self.provider:
            raise ValueError("gen_ai.system must match gen_ai.provider.name")
        if self.cached_input_tokens > self.input_tokens:
            raise ValueError("cached input tokens must be included in total input tokens")
        if self.budget_fallback and (self.scenario != "guarded" or self.tier != "fast_mini"):
            raise ValueError("budget fallback requires a guarded fast_mini record")
        return self

    @field_serializer("estimated_cost_usd", when_used="json")
    def serialize_cost(self, cost: Decimal) -> str:
        return format(cost, "f")


def aggregate_records(records: Iterable[LedgerRecord]) -> list[LedgerRecord]:
    cohorts: dict[tuple[Scenario, str, TrafficClass, Tier, bool, bool], LedgerRecord] = {}
    for row in records:
        key = (
            row.scenario,
            row.workload_id,
            row.traffic_class,
            row.tier,
            row.cached_input_tokens > 0,
            row.budget_fallback,
        )
        prior = cohorts.get(key)
        if prior is None:
            cohorts[key] = row
            continue
        cohorts[key] = prior.model_copy(
            update={
                "requests": prior.requests + row.requests,
                "input_tokens": prior.input_tokens + row.input_tokens,
                "output_tokens": prior.output_tokens + row.output_tokens,
                "cached_input_tokens": prior.cached_input_tokens + row.cached_input_tokens,
                "estimated_cost_usd": prior.estimated_cost_usd + row.estimated_cost_usd,
            }
        )
    return list(cohorts.values())


def write_ledger_json(path: Path, records: tuple[LedgerRecord, ...]) -> None:
    rows = [record.model_dump(mode="json", by_alias=True) for record in records]
    path.write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")


def write_ledger_csv(path: Path, records: tuple[LedgerRecord, ...]) -> None:
    columns = [field.alias or name for name, field in LedgerRecord.model_fields.items()]
    with path.open("w", encoding="utf-8", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=columns, lineterminator="\n")
        writer.writeheader()
        for record in records:
            row = record.model_dump(mode="json", by_alias=True)
            row["budget_fallback"] = "true" if record.budget_fallback else "false"
            writer.writerow(row)
