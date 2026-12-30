"""Command line for scenario analysis, chargeback exports, and policy review."""

import argparse
import json
from dataclasses import asdict
from datetime import date
from decimal import Decimal
from importlib.metadata import version
from pathlib import Path

from yaml import YAMLError

from ai_finops.catalog import default_catalog, load_catalog
from ai_finops.config import BudgetPolicy, Workload, read_yaml
from ai_finops.gateway import write_gateway
from ai_finops.ledger import write_ledger_csv, write_ledger_json
from ai_finops.report import write_report
from ai_finops.simulator import (
    BudgetUtilization,
    ScenarioMetrics,
    SimulationResult,
    savings_pct,
    simulate,
)


def add_simulation_inputs(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--catalog", type=Path, help="override the bundled reference pricing YAML")
    parser.add_argument("--policy", type=Path, required=True, help="budget policy YAML")
    parser.add_argument(
        "--workload",
        type=Path,
        nargs="+",
        action="extend",
        required=True,
        help="one or more synthetic workload YAML files",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ai-finops", description="Offline AI cost simulation")
    parser.add_argument("--version", action="version", version=version("ai-finops-unit-economics"))
    commands = parser.add_subparsers(dest="command", required=True)
    simulation = commands.add_parser("simulate", help="calculate a scenario comparison")
    add_simulation_inputs(simulation)
    simulation.add_argument("--ledger-json", type=Path, help="write JSON chargeback records")
    simulation.add_argument("--ledger-csv", type=Path, help="write CSV chargeback records")
    report = commands.add_parser("report", help="render a standalone executive report")
    add_simulation_inputs(report)
    report.add_argument("--html-out", type=Path, required=True, help="write the HTML report")
    validation = commands.add_parser("validate-policy", help="validate a budget policy YAML")
    validation.add_argument("--policy", type=Path, required=True)
    gateway = commands.add_parser("export-gateway", help="export a vendor-neutral YAML blueprint")
    gateway.add_argument("--policy", type=Path, required=True)
    gateway.add_argument("--yaml-out", type=Path, required=True)
    return parser


def metrics_dict(metrics: ScenarioMetrics) -> dict:
    return {
        **asdict(metrics),
        "blocked": metrics.blocked,
        "annualized_usd": metrics.annualized_usd,
        "usd_per_1000_served": metrics.usd_per_1000_served,
    }


def budgets_dict(budgets: tuple[BudgetUtilization, ...]) -> dict:
    return {
        item.scope_id: {
            "monthly_cap_usd": item.monthly_cap_usd,
            "guarded_spend_usd": item.guarded_spend_usd,
            "remaining_usd": item.remaining_usd,
            "utilization_pct": item.utilization_pct,
        }
        for item in budgets
    }


def summary(result: SimulationResult) -> dict:
    return {
        "pricing_effective_date": result.catalog.effective_date,
        "pricing_disclaimer": result.catalog.disclaimer,
        "currency": result.catalog.currency,
        "baseline": metrics_dict(result.baseline),
        "tiered_cached": metrics_dict(result.tiered_cached),
        "guarded": metrics_dict(result.guarded),
        "project_budgets": budgets_dict(result.project_budgets),
        "team_budgets": budgets_dict(result.team_budgets),
        "tiering_and_cache_savings_pct": savings_pct(
            result.baseline.monthly_usd, result.tiered_cached.monthly_usd
        ),
        "guarded_spend_reduction_pct": savings_pct(
            result.baseline.monthly_usd, result.guarded.monthly_usd
        ),
        "workloads": [
            {
                "workload_id": item.workload.workload_id,
                "provider": item.workload.provider,
                "baseline": metrics_dict(item.baseline),
                "tiered_cached": metrics_dict(item.tiered_cached),
                "guarded": metrics_dict(item.guarded),
            }
            for item in result.workloads
        ],
        "guardrail_events": [asdict(event) for event in result.events],
    }


def json_default(value: object) -> str:
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, date):
        return value.isoformat()
    raise TypeError(f"{type(value).__name__} is not JSON serializable")


def validate_paths(inputs: list[Path], outputs: list[Path]) -> None:
    output_paths = [path.resolve() for path in outputs]
    if len(set(output_paths)) != len(output_paths):
        raise ValueError("output paths must be distinct")
    if set(output_paths) & {path.resolve() for path in inputs}:
        raise ValueError("output paths must differ from input paths")


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        policy = BudgetPolicy.model_validate(read_yaml(args.policy))
        if args.command == "validate-policy":
            print(f"Policy valid. {len(policy.projects)} projects, {len(policy.teams)} teams.")
            return 0
        if args.command == "export-gateway":
            validate_paths([args.policy], [args.yaml_out])
            args.yaml_out.parent.mkdir(parents=True, exist_ok=True)
            write_gateway(args.yaml_out, policy)
            return 0
        inputs = [args.policy, *args.workload]
        catalog_source = args.catalog if args.catalog is not None else default_catalog()
        if isinstance(catalog_source, Path):
            inputs.append(catalog_source)
        outputs = (
            [args.html_out]
            if args.command == "report"
            else [path for path in (args.ledger_json, args.ledger_csv) if path is not None]
        )
        validate_paths(inputs, outputs)
        result = simulate(
            load_catalog(args.catalog),
            policy,
            [Workload.model_validate(read_yaml(path)) for path in args.workload],
        )
        for path in outputs:
            path.parent.mkdir(parents=True, exist_ok=True)
        if args.command == "report":
            write_report(args.html_out, result)
        else:
            if args.ledger_json:
                write_ledger_json(args.ledger_json, result.ledger)
            if args.ledger_csv:
                write_ledger_csv(args.ledger_csv, result.ledger)
            print(json.dumps(summary(result), default=json_default, indent=2))
    except (OSError, RuntimeError, ValueError, YAMLError) as error:
        parser.error(str(error))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
