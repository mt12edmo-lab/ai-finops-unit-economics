import csv
import json
import subprocess
import sys
from decimal import Decimal
from importlib.metadata import version
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from ai_finops.catalog import PricingCatalog
from ai_finops.ledger import LedgerRecord, write_ledger_csv
from ai_finops.report import render_html
from ai_finops.simulator import simulate

ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / "examples" / "policy.yaml"
WORKLOADS = sorted((ROOT / "examples" / "workloads").glob("*.yaml"))
INPUTS = ("--policy", str(POLICY), "--workload", *map(str, WORKLOADS))


def cli(*args, cwd):
    return subprocess.run(
        [sys.executable, "-m", "ai_finops.cli", *map(str, args)],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )


def test_simulate_and_ledger_exports(tmp_path):
    json_path = tmp_path / "new" / "json" / "ledger.json"
    csv_path = tmp_path / "new" / "csv" / "ledger.csv"
    result = cli(
        "simulate", *INPUTS, "--ledger-json", json_path, "--ledger-csv", csv_path, cwd=tmp_path
    )
    assert result.returncode == 0, result.stderr
    summary = json.loads(result.stdout)
    assert summary["baseline"]["served"] == summary["tiered_cached"]["served"] == 480_000
    assert summary["guarded"]["blocked"] > 0
    assert summary["guardrail_events"]
    data = json.loads(json_path.read_text(encoding="utf-8"))
    rows = [LedgerRecord.model_validate(row) for row in data]
    for scenario in ("baseline", "tiered_cached", "guarded"):
        assert sum(row.estimated_cost_usd for row in rows if row.scenario == scenario) == Decimal(
            summary[scenario]["monthly_usd"]
        )
    for key, scope in (("project_budgets", "project_id"), ("team_budgets", "team_id")):
        for scope_id, budget in summary[key].items():
            spend = sum(
                row.estimated_cost_usd
                for row in rows
                if row.scenario == "guarded" and getattr(row, scope) == scope_id
            )
            cap = Decimal(budget["monthly_cap_usd"])
            assert spend == Decimal(budget["guarded_spend_usd"])
            assert cap - spend == Decimal(budget["remaining_usd"])
            assert spend <= cap
            assert Decimal(budget["utilization_pct"]).quantize(Decimal(".000001")) == (
                spend / cap * 100
            ).quantize(Decimal(".000001"))
    required = {
        "gen_ai.system",
        "gen_ai.provider.name",
        "gen_ai.request.model",
        "gen_ai.usage.input_tokens",
        "gen_ai.usage.output_tokens",
        "gen_ai.usage.cache_read.input_tokens",
        "cost_center",
        "project_id",
        "estimated_cost_usd",
    }
    assert required <= data[0].keys()
    assert {row["gen_ai.provider.name"] for row in data} == {
        "aws.bedrock",
        "azure.ai.openai",
        "gcp.vertex_ai",
    }
    with csv_path.open(encoding="utf-8", newline="") as file:
        csv_rows = list(csv.DictReader(file))
    assert len(csv_rows) == len(data)
    assert {row["budget_fallback"] for row in csv_rows} == {"true", "false"}
    for csv_row, json_row in zip(csv_rows, data, strict=True):
        assert csv_row == {
            key: str(value).lower() if isinstance(value, bool) else str(value)
            for key, value in json_row.items()
        }


@pytest.mark.parametrize(
    "values",
    [
        {"gen_ai.usage.cache_read.input_tokens": 40_001},
        {"gen_ai.usage.input_tokens": -1},
        {"gen_ai.usage.output_tokens": 2.5},
        {"gen_ai.system": "aws.bedrock"},
        {"estimated_cost_usd": "-0.01"},
        {"cost_center": "=2+2"},
        {"budget_fallback": True},
        {"budget_fallback": "no"},
        {"budget_fallback": 1},
    ],
)
def test_ledger_rejects_invalid_fields(catalog, make_policy, make_workload, values):
    result = simulate(catalog, make_policy(), [make_workload()])
    data = result.ledger[0].model_dump(mode="json", by_alias=True)
    with pytest.raises(ValidationError):
        LedgerRecord.model_validate({**data, **values})


def test_empty_csv_has_stable_schema(tmp_path):
    file = tmp_path / "empty.csv"
    write_ledger_csv(file, ())
    with file.open(encoding="utf-8", newline="") as rows:
        reader = csv.DictReader(rows)
        assert "gen_ai.request.model" in reader.fieldnames
        assert list(reader) == []


def test_validate_and_export_gateway(tmp_path):
    valid = cli("validate-policy", "--policy", POLICY, cwd=tmp_path)
    assert valid.returncode == 0, valid.stderr
    assert "3 projects, 2 teams" in valid.stdout
    blueprint = tmp_path / "new" / "output" / "gateway.yaml"
    result = cli("export-gateway", "--policy", POLICY, "--yaml-out", blueprint, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    exported = yaml.safe_load(blueprint.read_text(encoding="utf-8"))
    assert exported["kind"] == "GatewayPolicyBlueprint"
    spec = exported["spec"]
    assert spec["on_missing_policy_or_budget_state"] == "deny"
    assert spec["budget_window"] == "utc_calendar_month"
    source = yaml.safe_load(POLICY.read_text(encoding="utf-8"))
    assert spec["teams"] == source["teams"]
    for project_id, project in spec["projects"].items():
        expected = source["projects"][project_id]
        for key in ("team_id", "monthly_cap_usd", "max_tokens_per_request", "on_budget_breach"):
            assert project[key] == expected[key]
        assert project["rate_limit"] == {
            "requests": expected["requests_per_minute"],
            "window_seconds": 60,
        }
        assert project["on_token_ceiling"] == "deny"
    fallback = spec["projects"]["customer-triage"]["fallback"]
    assert fallback["recheck_caps"] is True
    assert (
        fallback["degrade_at_fraction"]
        == source["projects"]["customer-triage"]["degrade_at_fraction"]
    )


def test_report_is_standalone_and_reproducible(tmp_path):
    file = tmp_path / "new" / "output" / "report.html"
    outcome = cli("report", *INPUTS, "--html-out", file, cwd=tmp_path)
    assert outcome.returncode == 0, outcome.stderr
    expected = file.read_bytes()
    html = expected.decode()
    for text in (
        "Portfolio comparison",
        "Workload economics",
        "Budget cap utilization",
        "Cost / 1,000 served",
        "Team soft threshold",
        "Guardrail triggers",
        "AWS Bedrock",
        "Azure OpenAI / Foundry",
        "Google Cloud Vertex AI",
    ):
        assert text in html
    assert "\u2014" not in html
    assert "https://" not in html
    assert "<script" not in html
    assert "<details" not in html
    assert "&lt; $0.01" in html
    assert "<style>" in html
    reversed_inputs = ("--policy", POLICY, "--workload", *reversed(WORKLOADS))
    assert cli("report", *reversed_inputs, "--html-out", file, cwd=tmp_path).returncode == 0
    assert file.read_bytes() == expected


def test_report_escapes_yaml_text(catalog, make_policy, make_workload):
    result = simulate(catalog, make_policy(), [make_workload(name="<script>alert(1)</script>")])
    report = render_html(result)
    assert "&lt;script&gt;" in report
    assert "<script>" not in report


def test_cli_invalid_policy_and_output_paths(tmp_path):
    invalid = tmp_path / "invalid.yaml"
    invalid.write_text("version: 42\n", encoding="utf-8")
    result = cli("validate-policy", "--policy", invalid, cwd=tmp_path)
    assert result.returncode == 2
    assert "validation error" in result.stderr
    result = cli("export-gateway", "--policy", POLICY, "--yaml-out", POLICY, cwd=tmp_path)
    assert result.returncode == 2
    assert "differ from input paths" in result.stderr


def test_cli_rejects_contradictory_fallback_policy(tmp_path, make_policy):
    data = make_policy().model_dump(mode="json")
    data["projects"]["project-a"]["allow_complex_fallback"] = True
    invalid = tmp_path / "policy.yaml"
    invalid.write_text(yaml.safe_dump(data), encoding="utf-8")
    result = cli("validate-policy", "--policy", invalid, cwd=tmp_path)
    assert result.returncode == 2
    assert "allow_complex_fallback requires" in result.stderr


def test_identical_output_paths_are_rejected_before_creating_directories(tmp_path):
    output = tmp_path / "new" / "ledger.txt"
    result = cli("simulate", *INPUTS, "--ledger-json", output, "--ledger-csv", output, cwd=tmp_path)
    assert result.returncode == 2
    assert "output paths must be distinct" in result.stderr
    assert not output.parent.exists()


def test_version(tmp_path):
    result = cli("--version", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == version("ai-finops-unit-economics")


def test_small_costs_use_fixed_point_strings_and_catalog_override(
    tmp_path, catalog, make_policy, uncached_frontier
):
    payload = catalog.model_dump(mode="json")
    payload["effective_date"] = "2025-12-31"
    payload["providers"]["azure.ai.openai"]["tiers"]["fast_mini"]["input_per_million"] = "0.04"
    pricing_path = tmp_path / "catalog.yaml"
    pricing_path.write_text(yaml.safe_dump(payload), encoding="utf-8")
    policy_path = tmp_path / "policy.yaml"
    policy_path.write_text(yaml.safe_dump(make_policy().model_dump(mode="json")), encoding="utf-8")
    workload = uncached_frontier(
        monthly_requests=1,
        routine={"input_tokens": 1, "output_tokens": 0},
        routing={"balanced_share_of_routine": "0", "fast_mini_share_of_routine": "1"},
    )
    workload_path = tmp_path / "workload.yaml"
    workload_path.write_text(yaml.safe_dump(workload.model_dump(mode="json")), encoding="utf-8")
    ledger_path = tmp_path / "ledger.json"
    inputs = ("--policy", policy_path, "--workload", workload_path, "--catalog", pricing_path)
    result = cli("simulate", *inputs, "--ledger-json", ledger_path, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    summary = json.loads(result.stdout)
    assert summary["pricing_effective_date"] == "2025-12-31"
    assert summary["guarded"]["monthly_usd"] == "0.00000004"
    assert summary["project_budgets"]["project-a"]["guarded_spend_usd"] == "0.00000004"
    ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    (guarded,) = [row for row in ledger if row["scenario"] == "guarded"]
    assert guarded["estimated_cost_usd"] == summary["guarded"]["monthly_usd"]
    assert guarded["pricing_effective_date"] == summary["pricing_effective_date"]

    report_path = tmp_path / "report.html"
    result = cli("report", *inputs, "--html-out", report_path, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert "Pricing snapshot 2025-12-31" in report_path.read_text(encoding="utf-8")


def test_report_renders_zero_volume_and_zero_spend(catalog, make_policy, make_workload):
    payload = catalog.model_dump()
    for tier in payload["providers"]["azure.ai.openai"]["tiers"].values():
        tier.update(input_per_million=0, output_per_million=0, cached_input_per_million=0)
    zero_catalog = PricingCatalog.model_validate(payload)
    result = simulate(
        zero_catalog, make_policy(project_cap="0", team_cap="0", ceiling=1), [make_workload()]
    )
    assert result.guarded.served == 0
    report = render_html(result)
    assert report.count('style="width:0.0000%"') == 3
    for section_id in ("comparison", "workloads", "budgets"):
        section = report.split(f'<h2 id="{section_id}">', 1)[1].split("</section>", 1)[0]
        assert '<td class="num">N/A</td>' in section
    assert "Request token ceiling" in report


def test_tracked_source_and_docs_have_no_em_dashes():
    if not (ROOT / ".git").exists():
        pytest.skip("requires a Git checkout")
    tracked = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT).decode().split("\0")
    suffixes = {".md", ".py", ".html", ".yaml", ".yml", ".toml", ".css", ".js", ".rst", ".txt"}
    flagged = []
    for name in filter(None, tracked):
        path = ROOT / name
        if path.suffix in suffixes or path.name == "LICENSE":
            if "\u2014" in path.read_text(encoding="utf-8"):
                flagged.append(name)
    assert not flagged, f"Em dashes found in {', '.join(flagged)}"
