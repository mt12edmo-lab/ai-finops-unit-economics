"""Build one offline HTML report from the simulation result."""

from decimal import Decimal
from html import escape
from pathlib import Path

from ai_finops.catalog import PROVIDER_LABELS
from ai_finops.simulator import BudgetUtilization, SimulationResult, savings_pct

SCENARIOS = ("Frontier baseline", "Tiered + cached", "With guardrails")
TRIGGER_LABELS = {
    "request_token_ceiling": "Request token ceiling",
    "project_monthly_cap": "Project monthly cap",
    "team_monthly_cap": "Team monthly cap",
    "project_soft_threshold": "Project soft threshold",
    "team_soft_threshold": "Team soft threshold",
}

STYLES = """
:root {
  color-scheme: light;
  --ink: #172736;
  --muted: #476171;
  --paper: #f2f6f8;
  --line: #d4e0e5;
  --teal: #007363;
  --navy: #112e42;
  font-family: system-ui, -apple-system, "Segoe UI", sans-serif;
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--paper); color: var(--ink); line-height: 1.55; }
header { background: var(--navy); color: white; border-bottom: 5px solid #32b99f; }
.wrap { width: min(1140px, calc(100% - 2.5rem)); margin: auto; }
header .wrap { padding: 2.4rem 0 2.55rem; }
h1, h2, p { margin: 0; }
h1 { font-size: clamp(2rem, 5vw, 3.4rem); line-height: 1.1; letter-spacing: -.045em; }
h2 { font-size: 1.35rem; letter-spacing: -.02em; }
header p { color: #cae1ec; margin-top: .6rem; max-width: 48rem; }
.snapshot { font-size: .9rem; color: #a0e5d7; margin-top: 1.05rem; }
main { padding: 1.6rem 0 2.6rem; }
.cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(205px, 1fr)); gap: .9rem; }
.card, .panel { background: white; border: 1px solid var(--line); border-radius: .8rem; }
.card { padding: 1.05rem 1.15rem; }
.card strong { display: block; font-size: 1.85rem; line-height: 1.2; letter-spacing: -.04em; }
.card:first-child strong { color: var(--teal); }
.card p, .note { color: var(--muted); font-size: .9rem; }
.card .label { font-weight: 650; margin-bottom: .3rem; }
.card .note { margin-top: .25rem; }
.panel { margin-top: 1.1rem; padding: 1.2rem; }
.panel > .note { margin: .2rem 0 .8rem; }
.portfolio { display: grid; grid-template-columns: minmax(0, 1fr); gap: .8rem; }
.bars { margin: .2rem 0; display: grid; gap: .75rem; }
.bar-label { display: flex; justify-content: space-between; gap: 1rem; font-size: .88rem; }
.track { height: .55rem; border-radius: 1rem; background: #e6edf0; margin-top: .32rem; }
.fill { height: 100%; border-radius: inherit; background: #496d86; }
.bar:nth-child(2) .fill { background: #078574; }
.bar:nth-child(3) .fill { background: #224e65; }
.scroll { overflow-x: auto; }
.scroll:focus-visible { outline: 2px solid var(--teal); outline-offset: 2px; }
table { width: 100%; border-collapse: collapse; font-size: .9rem; font-variant-numeric: tabular-nums; }
th, td { padding: .58rem .7rem; text-align: left; border-bottom: 1px solid var(--line); }
thead { background: #eaf2f5; }
thead th { color: #2f4d61; }
tbody th { font-weight: 650; }
tbody tr:last-child > * { border-bottom: 0; }
.num { text-align: right; white-space: nowrap; }
.detail { display: block; color: var(--muted); font-weight: 400; font-size: .8rem; }
#triggers { margin-bottom: .65rem; }
footer { margin-top: 1.15rem; color: var(--muted); font-size: .87rem; }
footer p + p { margin-top: .4rem; }
@media (min-width: 880px) {
  .portfolio { grid-template-columns: minmax(0, 1fr) minmax(0, 2.1fr); gap: 1.25rem; }
}
@media print {
  @page { margin: .55in; }
  body { background: white; }
  header { color: var(--ink); background: white; }
  .wrap { width: 100%; }
  header .wrap, main { padding: .7rem 0; }
  header p, .snapshot { color: var(--muted); }
  .cards { grid-template-columns: repeat(4, minmax(0, 1fr)); gap: .5rem; }
  .card { padding: .55rem .65rem; }
  .card strong { font-size: 1.4rem; }
  .card p, .note { font-size: .78rem; }
  .panel { margin-top: .65rem; padding: .75rem; }
  .portfolio { display: block; }
  .bars { display: none; }
  h2 { break-after: avoid; }
  .card, tr { break-inside: avoid; }
  .scroll { overflow: visible; }
  table { font-size: .72rem; }
  th, td { padding: .3rem; }
  thead .num { white-space: normal; }
}
"""


def dollars(value: Decimal | None) -> str:
    return f"${value:,.2f}" if value is not None else "N/A"


def percent(value: Decimal | None) -> str:
    return f"{value:.1f}%" if value is not None else "N/A"


def report_text(value: str) -> str:
    return escape(value.replace("\u2014", " - "))


def budget_headroom(value: Decimal) -> str:
    return "&lt; $0.01" if 0 < value < Decimal("0.01") else dollars(value)


def budget_rows(items: tuple[BudgetUtilization, ...], scope: str) -> str:
    return "".join(
        f'<tr><th scope="row">{escape(item.scope_id)}<span class="detail">{scope}</span></th>'
        f'<td class="num">{dollars(item.monthly_cap_usd)}</td>'
        f'<td class="num">{dollars(item.guarded_spend_usd)}</td>'
        f'<td class="num">{budget_headroom(item.remaining_usd)}</td>'
        f'<td class="num">{percent(item.utilization_pct)}</td></tr>'
        for item in items
    )


def render_html(result: SimulationResult) -> str:
    baseline, optimized, guarded = result.baseline, result.tiered_cached, result.guarded
    savings = savings_pct(baseline.monthly_usd, optimized.monthly_usd)
    cards = (
        ("Savings from tiering + cache", percent(savings), "At full request volume"),
        ("Guarded monthly spend", dollars(guarded.monthly_usd), "Estimated inference cost"),
        ("Guarded annualized spend", dollars(guarded.annualized_usd), "12 identical months"),
        ("Requests blocked", f"{guarded.blocked:,}", f"Of {guarded.demand:,} monthly requests"),
    )
    card_html = "".join(
        f'<article class="card"><p class="label">{label}</p><strong>{value}</strong>'
        f'<p class="note">{note}</p></article>'
        for label, value, note in cards
    )
    scenarios = (baseline, optimized, guarded)
    scale = max(metrics.monthly_usd for metrics in scenarios)
    bar_html = "".join(
        f'<div class="bar"><div class="bar-label"><span>{label}</span>'
        f"<strong>{dollars(metrics.monthly_usd)}</strong></div>"
        '<div class="track" aria-hidden="true"><div class="fill" '
        f'style="width:{metrics.monthly_usd / scale * 100 if scale else 0:.4f}%"></div></div></div>'
        for label, metrics in zip(SCENARIOS, scenarios, strict=True)
    )
    metrics_table = (
        ("Monthly spend", [dollars(s.monthly_usd) for s in scenarios]),
        ("Annualized spend", [dollars(s.annualized_usd) for s in scenarios]),
        ("Cost per 1,000 served", [dollars(s.usd_per_1000_served) for s in scenarios]),
        ("Requests served", [f"{s.served:,}" for s in scenarios]),
        ("Requests blocked", [f"{s.blocked:,}" for s in scenarios]),
        ("Fallback to mini", [f"{s.degraded:,}" for s in scenarios]),
    )
    scenario_headers = "".join(f'<th class="num" scope="col">{name}</th>' for name in SCENARIOS)
    scenario_rows = "".join(
        f'<tr><th scope="row">{label}</th>'
        + "".join(f'<td class="num">{value}</td>' for value in values)
        + "</tr>"
        for label, values in metrics_table
    )
    workload_rows = "".join(
        f'<tr><th scope="row">{report_text(item.workload.name)}'
        f'<span class="detail">{PROVIDER_LABELS[item.workload.provider]}</span></th>'
        f'<td class="num">{dollars(item.baseline.monthly_usd)}</td>'
        f'<td class="num">{dollars(item.tiered_cached.monthly_usd)}</td>'
        f'<td class="num">{percent(savings_pct(item.baseline.monthly_usd, item.tiered_cached.monthly_usd))}</td>'
        f'<td class="num">{dollars(item.guarded.monthly_usd)}</td>'
        f'<td class="num">{dollars(item.guarded.usd_per_1000_served)}</td>'
        f'<td class="num">{item.guarded.served:,}</td>'
        f'<td class="num">{item.guarded.degraded:,}</td>'
        f'<td class="num">{item.guarded.blocked:,}</td></tr>'
        for item in result.workloads
    )
    event_rows = "".join(
        f'<tr><th scope="row">{escape(event.workload_id)}'
        f'<span class="detail">{escape(event.project_id)} / {escape(event.team_id)}</span></th>'
        f"<td>{event.traffic_class.title()} / {event.proposed_tier.replace('_', ' ')}"
        f'<span class="detail">{"Cache hit" if event.cache_hit else "Cache miss"}</span></td>'
        f"<td>{', '.join(TRIGGER_LABELS[key] for key in event.triggers)}</td>"
        f'<td class="num">{event.requests:,}</td><td class="num">{event.degraded_requests:,}</td>'
        f'<td class="num">{event.blocked_requests:,}</td></tr>'
        for event in result.events
    )
    event_table = (
        f"""<div class="scroll" tabindex="0" role="region" aria-label="Guardrail event details">
<table><thead><tr><th scope="col">Workload</th><th scope="col">Planned route</th>
<th scope="col">Trigger</th><th class="num" scope="col">Affected</th>
<th class="num" scope="col">Fallback</th><th class="num" scope="col">Blocked</th></tr></thead>
<tbody>{event_rows}</tbody></table></div>"""
        if result.events
        else "<p>No guardrail triggers fired for these workloads.</p>"
    )
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>AI inference unit economics | Executive scenario explorer</title>
<style>{STYLES}</style>
</head>
<body>
<header><div class="wrap">
<h1>AI inference unit economics</h1>
<p>Compare frontier-only spend with tiering, cache reuse, and hard budget controls.</p>
<p class="snapshot">Pricing snapshot {result.catalog.effective_date.isoformat()} · USD · Synthetic workloads</p>
</div></header>
<main class="wrap">
<section class="cards" aria-label="Key results">{card_html}</section>
<section class="panel" aria-labelledby="comparison">
<h2 id="comparison">Portfolio comparison</h2>
<p class="note">Lower guarded spend can reflect fewer requests served. The full-volume case isolates tiering and cache savings.</p>
<div class="portfolio">
<div class="bars" aria-label="Monthly spend by scenario">{bar_html}</div>
<div class="scroll" tabindex="0" role="region" aria-label="Scenario comparison table">
<table><thead><tr><th scope="col">Metric</th>{scenario_headers}</tr></thead>
<tbody>{scenario_rows}</tbody></table></div>
</div></section>
<section class="panel" aria-labelledby="workloads">
<h2 id="workloads">Workload economics</h2>
<p class="note">Spend and request counts are monthly. Savings use the full-volume case. Unit costs and request counts reflect guardrails.</p>
<div class="scroll" tabindex="0" role="region" aria-label="Workload comparison table">
<table><thead><tr><th scope="col">Workload</th><th class="num" scope="col">Baseline</th>
<th class="num" scope="col">Tiered + cached</th><th class="num" scope="col">Savings</th>
<th class="num" scope="col">Guarded spend</th><th class="num" scope="col">Cost / 1,000 served</th>
<th class="num" scope="col">Served</th><th class="num" scope="col">Fallback</th>
<th class="num" scope="col">Blocked</th></tr></thead><tbody>{workload_rows}</tbody></table>
</div></section>
<section class="panel" aria-labelledby="budgets">
<h2 id="budgets">Budget cap utilization</h2>
<p class="note">Projects draw from shared team budgets. Utilization is based on guarded spend.</p>
<div class="scroll" tabindex="0" role="region" aria-label="Budget cap utilization table">
<table><thead><tr><th scope="col">Scope</th><th class="num" scope="col">Monthly cap</th>
<th class="num" scope="col">Guarded spend</th><th class="num" scope="col">Remaining</th>
<th class="num" scope="col">Utilization</th></tr></thead>
<tbody>{budget_rows(result.team_budgets, "Team")}{budget_rows(result.project_budgets, "Project")}</tbody></table>
</div></section>
<section class="panel" aria-labelledby="triggers">
<h2 id="triggers">Guardrail triggers ({len(result.events):,} cohorts)</h2>
{event_table}
</section>
<footer>
<p>{report_text(result.catalog.disclaimer)}</p>
<p>Estimates cover text inference and cached input reads. They exclude cache writes, storage, retrieval, fees, and taxes. Tier labels express planning assumptions. Quality and latency require separate measurement.</p>
</footer>
</main>
</body>
</html>
"""


def write_report(path: Path, result: SimulationResult) -> None:
    path.write_text(render_html(result), encoding="utf-8")
