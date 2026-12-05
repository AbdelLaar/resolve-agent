"""Business case model: turn measured system performance into numbers a CFO acts on.

A CFO doesn't buy "92% eval pass rate". They buy:
  * cost per resolved ticket, before vs after
  * net monthly savings (after ALL run costs: tokens, infra, people)
  * payback period on the implementation cost
  * how sensitive that is to our key assumption (the automation rate)

Two rules of credibility:
1. Every input is either MEASURED (from evals/production: automation rate, LLM cost
   per ticket) or an ASSUMPTION agreed with the client (agent cost per ticket, volume).
   Label which is which.
2. Show the downside case. A business case that only works at the optimistic
   automation rate isn't one.

Run:  python -m app.business.roi --automation-rate 0.45 --llm-cost-per-ticket 0.03
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass


@dataclass
class ROIInputs:
    monthly_tickets: int = 20_000  # assumption: client's ticket volume
    human_cost_per_ticket: float = 6.50  # assumption: fully loaded agent cost / ticket (USD)
    automation_rate: float = 0.45  # MEASURED: share resolved with no human
    llm_cost_per_ticket: float = 0.03  # MEASURED: avg model spend per ticket
    platform_cost_monthly: float = 6_000.0  # assumption: cloud, observability, ~0.25 FTE to run & improve it
    implementation_cost: float = 150_000.0  # assumption: one-time build, integration, change management
    # Share of freed agent time that becomes real cash (attrition not backfilled, fewer seasonal temps,
    # less overtime). 100% is almost never true; agree this number with the client's finance team.
    savings_realisation_rate: float = 0.7
    # Upside lever, default 0 (conservative): escalations arrive triaged & summarised, so humans
    # handle them faster. Only claim it once you've measured it in a pilot.
    escalation_efficiency_gain: float = 0.0


def compute_roi(i: ROIInputs) -> dict:
    n, h, r = i.monthly_tickets, i.human_cost_per_ticket, i.savings_realisation_rate
    baseline_monthly = n * h
    automated = n * i.automation_rate
    escalated = n - automated
    # Labour cost avoided: automated tickets fully, escalated tickets by the efficiency gain, x realisation.
    labour_saved = (automated * h + escalated * h * i.escalation_efficiency_gain) * r
    llm_monthly = n * i.llm_cost_per_ticket
    savings = labour_saved - llm_monthly - i.platform_cost_monthly
    after_monthly = baseline_monthly - savings
    payback = i.implementation_cost / savings if savings > 0 else None
    year1_net = savings * 12 - i.implementation_cost
    # Break-even automation rate: below this, the project loses money every month.
    # Solve labour_saved(a) = llm + platform for a.
    fixed = llm_monthly + i.platform_cost_monthly - n * h * i.escalation_efficiency_gain * r
    per_rate = n * h * (1 - i.escalation_efficiency_gain) * r
    break_even_rate = max(0.0, fixed / per_rate) if per_rate > 0 else None
    return {
        "inputs": asdict(i),
        "baseline_monthly_cost": round(baseline_monthly, 2),
        "after_monthly_cost": round(after_monthly, 2),
        "monthly_net_savings": round(savings, 2),
        "annual_net_savings_run_rate": round(savings * 12, 2),
        "year1_net_after_implementation": round(year1_net, 2),
        "year1_roi_pct": round(100 * year1_net / i.implementation_cost, 1) if i.implementation_cost else None,
        "payback_months": round(payback, 1) if payback else None,
        "cost_per_ticket_before": round(i.human_cost_per_ticket, 2),
        "cost_per_ticket_after": round(after_monthly / i.monthly_tickets, 2),
        "break_even_automation_rate": round(break_even_rate, 3) if break_even_rate is not None else None,
        "hours_freed_monthly_at_8min_per_ticket": round(automated * 8 / 60),
    }


def sensitivity(i: ROIInputs, deltas=(-0.15, -0.05, 0.0, 0.05, 0.15)) -> list[dict]:
    rows = []
    for d in deltas:
        rate = min(1.0, max(0.0, i.automation_rate + d))
        r = compute_roi(ROIInputs(**{**asdict(i), "automation_rate": rate}))
        rows.append(
            {
                "automation_rate": round(rate, 2),
                "monthly_net_savings": r["monthly_net_savings"],
                "payback_months": r["payback_months"],
            }
        )
    return rows


def to_markdown(r: dict, sens: list[dict]) -> str:
    i = r["inputs"]
    lines = [
        "| Metric | Value |",
        "|---|---|",
        f"| Monthly tickets | {i['monthly_tickets']:,} |",
        f"| Automation rate (measured) | {i['automation_rate']:.0%} |",
        f"| Cost per ticket: before -> after | ${r['cost_per_ticket_before']:.2f} -> "
        f"${r['cost_per_ticket_after']:.2f} |",
        f"| Monthly cost: before -> after | ${r['baseline_monthly_cost']:,.0f} -> ${r['after_monthly_cost']:,.0f} |",
        f"| **Net monthly savings** | **${r['monthly_net_savings']:,.0f}** |",
        f"| Payback on ${i['implementation_cost']:,.0f} implementation | {r['payback_months']} months |",
        f"| Year-1 net (after implementation) | ${r['year1_net_after_implementation']:,.0f} |",
        f"| Break-even automation rate | {r['break_even_automation_rate']:.0%} |",
        "",
        "Sensitivity to automation rate:",
        "",
        "| Automation rate | Net monthly savings | Payback (months) |",
        "|---|---|---|",
    ]
    lines += [
        f"| {s['automation_rate']:.0%} | ${s['monthly_net_savings']:,.0f} | {s['payback_months']} |" for s in sens
    ]
    return "\n".join(lines)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for name, value in asdict(ROIInputs()).items():
        p.add_argument("--" + name.replace("_", "-"), type=type(value), default=value)
    p.add_argument("--json", action="store_true")
    args = vars(p.parse_args())
    as_json = args.pop("json")
    inputs = ROIInputs(**args)
    result, sens = compute_roi(inputs), sensitivity(inputs)
    print(json.dumps({**result, "sensitivity": sens}, indent=2) if as_json else to_markdown(result, sens))


if __name__ == "__main__":
    main()
