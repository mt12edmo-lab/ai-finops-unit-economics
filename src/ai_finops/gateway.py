"""Export a vendor-neutral reference configuration from the same policy."""

from pathlib import Path

import yaml

from ai_finops.config import BudgetPolicy


def write_gateway(path: Path, policy: BudgetPolicy) -> None:
    config = {
        "apiVersion": "ai-finops/v1alpha1",
        "kind": "GatewayPolicyBlueprint",
        "spec": {
            "currency": "USD",
            "budget_window": "utc_calendar_month",
            "budget_accounting": "reserve_estimated_max_and_reconcile_actual",
            "on_missing_policy_or_budget_state": "deny",
            "projects": {
                project_id: {
                    "team_id": project.team_id,
                    "rate_limit": {"requests": project.requests_per_minute, "window_seconds": 60},
                    "max_tokens_per_request": project.max_tokens_per_request,
                    "on_token_ceiling": "deny",
                    "monthly_cap_usd": format(project.monthly_cap_usd, "f"),
                    "on_budget_breach": project.on_budget_breach,
                    "fallback": {
                        "tier": "fast_mini",
                        "allow_complex": project.allow_complex_fallback,
                        "degrade_at_fraction": format(project.degrade_at_fraction, "f"),
                        "assume_cache_miss": True,
                        "require_lower_cost": True,
                        "recheck_caps": True,
                        "on_failure": "deny",
                    }
                    if project.on_budget_breach == "degrade_to_mini"
                    else None,
                }
                for project_id, project in sorted(policy.projects.items())
            },
            "teams": {
                team_id: {
                    "cost_center": team.cost_center,
                    "monthly_cap_usd": format(team.monthly_cap_usd, "f"),
                }
                for team_id, team in sorted(policy.teams.items())
            },
        },
    }
    path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
