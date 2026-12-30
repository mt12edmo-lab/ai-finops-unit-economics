# AI FinOps Unit Economics

Multi-cloud AI FinOps simulator and budget guardrail blueprint for AWS Bedrock, Azure OpenAI / Foundry, and Google Cloud Vertex AI.

CFOs and platform leaders need to answer two questions before scaling AI usage. What does serving 1,000 requests cost, and what happens when a project or team approaches its monthly cap? This simulator compares the cost of serving the same workload with a frontier-only model and with tiering plus cache reuse. A third scenario shows what the proposed policy would spend, which requests would move to a smaller model, and which requests it would block.

[Executive sample report](examples/sample_report.html) · [Pricing catalog](catalog/pricing.yaml) · [Example budget policy](examples/policy.yaml)

## Architecture

```mermaid
flowchart LR
    C[Dated public pricing] --> S[Deterministic scenario engine]
    W[Synthetic workloads] --> S
    P[Project and team policy] --> S
    S --> R[Executive HTML report]
    S --> L[JSON and CSV chargeback ledger]
    P --> G[Gateway YAML blueprint]
```

## Five-minute quickstart

From the repository root, use Python 3.11 or newer.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"

ai-finops --version
ai-finops validate-policy --policy examples/policy.yaml
ai-finops report --policy examples/policy.yaml --workload examples/workloads/*.yaml \
  --html-out out/report.html
ai-finops simulate --policy examples/policy.yaml --workload examples/workloads/*.yaml \
  --ledger-json out/chargeback.json --ledger-csv out/chargeback.csv > out/simulation.json
ai-finops export-gateway --policy examples/policy.yaml --yaml-out out/gateway.yaml
```

Open `out/report.html` in a browser. To try another case, change a project cap, a routine routing share, or a cache hit rate in the YAML and rerun the report. Use `--catalog path/to/pricing.yaml` with either simulation command to use another dated snapshot. The package includes the default catalog and works outside the repository when given workload and policy paths.

## Reading the scenarios

| Scenario | Work delivered | Economic question |
| --- | --- | --- |
| Frontier baseline | All requests use the frontier model at full token rates | How much would the current model mix cost? |
| Tiered + cached | All requests are served. Routine traffic can move down a tier and eligible input can use a cached rate | How much does optimization save at the same volume? |
| With guardrails | The engine enforces each project cap, shared team cap, and combined input and output token ceiling | What spend and service volume would this policy allow? |

Cost per 1,000 divides estimated monthly spend by the number of requests served and returns N/A when none are served. Annualized burn multiplies the modeled month by 12. Savings compare the first two scenarios. Guarded spend can also drop when demand is blocked.

Workload profiles specify monthly volume, token counts for routine and complex requests, and the share eligible for routine routing. The engine rounds routine volume, lower-tier allocations, and cache-hit counts down to whole requests. Any routing remainder stays on frontier. A cache hit prices the specified fraction of input at the catalog cache-read rate, or at the stated discount from the full input rate. The simulation treats semantic matches as reusable input. It bills all output tokens and does not serve cached answers.

The engine processes workloads by ID, then complex before routine, frontier before balanced before fast/mini, and cache hits before misses. Caps are shared across workloads in the same project or team. A request that fits both hard caps exactly can proceed.

A project with `on_budget_breach: degrade_to_mini` can set `degrade_at_fraction` between 0 (exclusive) and 1 (inclusive). When the next planned request would cross that share of either the project cap or the shared team cap, eligible traffic moves to fast/mini. The threshold defaults to 1, so existing policies switch routes only when a hard cap would be exceeded. Fallback assumes a cache miss, must cost less than the planned route, and must fit both hard caps. Complex fallback requires explicit opt-in. A token ceiling breach always blocks the request. Cohort order determines which traffic uses available budget first.

The report and CLI list guarded spend, remaining headroom, and utilization for each project and team. A project can have unused budget after its team reaches the cap. Utilization is N/A when a cap is zero. The workload table shows guarded cost per 1,000 served and how many requests moved to fast/mini.

Chargeback files contain aggregated cohorts with a `scenario` column. Filter to `guarded` for one policy's projected charges. The ledger includes integer input, output, and cache-read token totals. Total input includes cache reads. The CLI summary and ledger use fixed-point USD strings to preserve precision. Ledger CSV uses lowercase `true` and `false` for the fallback flag. The ledger includes the current `gen_ai.provider.name` field and the requested legacy `gen_ai.system` field. [OpenTelemetry GenAI conventions](https://github.com/open-telemetry/semantic-conventions-genai/releases/tag/v0.1.0)

## Implementation Boundaries

| Area | Built in v0.1 | Deliberately out of scope |
| --- | --- | --- |
| Pricing | Nine USD reference rates across three cloud providers. Frontier, balanced, and fast/mini tiers with qualitative latency bands | Live pricing, deployment availability, regional comparisons, negotiated rates, and long-context price steps |
| Economics | Text inference, cached input reads, predictable traffic allocation, and monthly and annualized cost | Retrieval, cache writes and storage, grounding, fees, taxes, model quality scoring, and measured latency |
| Budget controls | One synthetic month of shared project and team caps, token ceilings, and conservative fallback | Production admission control, concurrent reservations, streaming reconciliation, and request arrival timing |
| Chargeback | Validated JSON and CSV for admitted cohorts at estimated list rates | Tracing SDK and OTLP export, invoice reconciliation, and billing integrations |
| Gateway | Vendor-neutral policy blueprint including per-project requests per minute | Vendor adapters and executable gateway policies. Rate limits are exported because workloads have no arrival timestamps |
| Reporting | Standalone HTML cards, spend bars, comparison tables, and guardrail details | Hosted dashboards and live telemetry |

## Data Integrity

Workloads, project IDs, and cost centers are 100% synthetic. The repository contains zero proprietary employer or client assets and requires zero cloud credentials. Runtime simulation and exports use local inputs only.

The catalog uses public rates compiled on **December 29, 2026**. These are reference snapshots for planning. Actual invoices depend on deployment, region, usage, and commercial terms. Tier and latency labels are simulator classifications. Gemini 2.5 is the reference generation and its rates remain published on the Google Cloud pricing page. [Anthropic Bedrock list prices](https://assets.claude.com/b53f28c41b080e9544977cc2e67c482f1a137781.pdf#page=10) · [Azure OpenAI pricing](https://azure.microsoft.com/en-us/pricing/details/azure-openai/) · [Microsoft Foundry GPT-5 snapshot rates](https://devblogs.microsoft.com/foundry/whats-new-in-azure-ai-foundry-august-2025/#pricing-per-1m-tokens) · [Google Cloud Gemini rates](https://cloud.google.com/model-garden/pricing)

## Verification

```sh
python -m pytest
ruff check .
ruff format --check .
```

Licensed under the [MIT License](LICENSE).
