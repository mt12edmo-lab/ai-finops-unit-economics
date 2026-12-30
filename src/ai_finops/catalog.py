"""Load a dated public pricing snapshot and price token usage with decimals."""

from datetime import date
from decimal import Decimal
from importlib.resources import files
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Literal, Self

from pydantic import HttpUrl, model_validator

from ai_finops.config import (
    Identifier,
    Money,
    PricingLabel,
    Provider,
    Spec,
    Tier,
    parse_yaml,
    read_yaml,
)

PROVIDERS: tuple[Provider, ...] = ("aws.bedrock", "azure.ai.openai", "gcp.vertex_ai")
TIERS: tuple[Tier, ...] = ("frontier", "balanced", "fast_mini")
PROVIDER_LABELS: dict[Provider, str] = {
    "aws.bedrock": "AWS Bedrock",
    "azure.ai.openai": "Azure OpenAI / Foundry",
    "gcp.vertex_ai": "Google Cloud Vertex AI",
}
MILLION = Decimal(1_000_000)


class ModelRate(Spec):
    model_id: Identifier
    latency_band: Literal["higher", "moderate", "lower"]
    input_per_million: Money
    output_per_million: Money
    cached_input_per_million: Money

    @model_validator(mode="after")
    def validate_cache_rate(self) -> Self:
        if self.cached_input_per_million > self.input_per_million:
            raise ValueError("cached input rate cannot exceed regular input rate")
        return self

    def request_cost(
        self,
        input_tokens: int,
        output_tokens: int,
        cached_input_tokens: int = 0,
        cached_token_discount: Decimal | None = None,
    ) -> Decimal:
        if not 0 <= cached_input_tokens <= input_tokens or output_tokens < 0:
            raise ValueError("invalid token counts")
        if cached_token_discount is None:
            cache_rate = self.cached_input_per_million
        else:
            if not 0 <= cached_token_discount <= 1:
                raise ValueError("cached token discount must be between 0 and 1")
            cache_rate = self.input_per_million * (1 - cached_token_discount)
        return (
            (input_tokens - cached_input_tokens) * self.input_per_million
            + cached_input_tokens * cache_rate
            + output_tokens * self.output_per_million
        ) / MILLION


class ProviderRates(Spec):
    source: HttpUrl
    pricing_page: HttpUrl | None = None
    rate_scope: PricingLabel
    tiers: dict[Tier, ModelRate]

    @model_validator(mode="after")
    def validate_tiers(self) -> Self:
        if self.tiers.keys() != set(TIERS):
            raise ValueError("each provider requires frontier, balanced, and fast_mini rates")
        if len({rate.model_id for rate in self.tiers.values()}) != len(TIERS):
            raise ValueError("model IDs must be distinct within a provider")
        return self


class PricingCatalog(Spec):
    effective_date: date
    currency: Literal["USD"]
    disclaimer: PricingLabel
    providers: dict[Provider, ProviderRates]

    @model_validator(mode="after")
    def validate_providers(self) -> Self:
        if self.providers.keys() != set(PROVIDERS):
            raise ValueError("catalog requires Bedrock, Azure OpenAI, and Vertex AI rates")
        return self

    def rate(self, provider: Provider, tier: Tier) -> ModelRate:
        return self.providers[provider].tiers[tier]


def default_catalog() -> Traversable:
    bundled = files("ai_finops").joinpath("pricing.yaml")
    if bundled.is_file():
        return bundled
    return Path(__file__).resolve().parents[2] / "catalog" / "pricing.yaml"


def load_catalog(path: Path | None = None) -> PricingCatalog:
    if path is not None:
        return PricingCatalog.model_validate(read_yaml(path))
    return PricingCatalog.model_validate(parse_yaml(default_catalog().read_text(encoding="utf-8")))
