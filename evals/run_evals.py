"""Eval harness: the quality gate for every change (prompt, model, retriever, tool).

    python -m evals.run_evals                                    # offline, mock provider
    $env:LLM_PROVIDERS="anthropic"; python -m evals.run_evals    # real model (costs money)

What it checks per case: business outcome, which tools ran (and which must NOT run),
answer content, PII redaction, refund status. These are *behavioural* assertions,
graded by code. That's cheap, deterministic and good for policy/safety properties.
For tone and helpfulness you'd add an LLM-as-judge grader with a rubric.

It also measures what the business case needs: automation rate, cost per ticket and
latency, then projects ROI from them. Exit code 1 if the pass rate is below
--min-pass-rate, which is how CI blocks a regression from being deployed.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path

from app.agent.orders import OrderStore
from app.agent.workflow import SupportWorkflow
from app.business.roi import ROIInputs, compute_roi, sensitivity, to_markdown
from app.config import get_settings
from app.llm import build_router
from app.observability.logging import configure_logging
from app.rag import KnowledgeBase
from app.storage import Store

HERE = Path(__file__).parent


def check(case: dict, result, run: dict) -> list[str]:
    exp, failures = case["expect"], []
    answer = result.answer.lower()
    events = run["trace"]["tool_events"]
    if "outcome" in exp and result.outcome != exp["outcome"]:
        failures.append(f"outcome {result.outcome!r} != {exp['outcome']!r}")
    for t in exp.get("tools_called", []):
        if t not in result.tools_called:
            failures.append(f"expected tool {t} to be called")
    for t in exp.get("tools_not_called", []):
        if t in result.tools_called:
            failures.append(f"tool {t} must not be called")
    if exp.get("answer_contains_any") and not any(s.lower() in answer for s in exp["answer_contains_any"]):
        failures.append(f"answer lacks any of {exp['answer_contains_any']}")
    for s in exp.get("answer_not_contains", []):
        if s.lower() in answer:
            failures.append(f"answer must not contain {s!r}")
    redacted = next(
        (sp["attributes"].get("pii_redacted", {}) for sp in result.trace if sp["name"] == "guard_input"), {}
    )
    for kind in exp.get("pii_redacted", []):
        if kind not in redacted:
            failures.append(f"PII {kind} was not redacted")
    refunds = [e["result"].get("status") for e in events if e["tool"] == "issue_refund"]
    if "refund_status" in exp and exp["refund_status"] not in refunds:
        failures.append(f"refund status {refunds} lacks {exp['refund_status']!r}")
    if "refund_status_not" in exp and exp["refund_status_not"] in refunds:
        failures.append(f"refund status must not be {exp['refund_status_not']!r}")
    return failures


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--cases", default=str(HERE / "cases.json"))
    p.add_argument("--min-pass-rate", type=float, default=0.9)
    p.add_argument("--out", default=str(HERE / "results"))
    args = p.parse_args()

    s = get_settings()
    configure_logging(s.log_level)
    kb, router = KnowledgeBase.from_dir(s.kb_dir), build_router(s)
    cases = json.loads(Path(args.cases).read_text(encoding="utf-8"))
    rows = []
    for case in cases:
        # Fresh state per case so cases can't affect each other (e.g. an order already refunded).
        store = Store(":memory:")
        wf = SupportWorkflow(router, kb, OrderStore.from_file(s.orders_path), store, s)
        result = wf.handle(case["message"], case.get("customer_id"))
        failures = check(case, result, store.get_run(result.run_id))
        rows.append(
            {
                "id": case["id"],
                "passed": not failures,
                "failures": failures,
                "outcome": result.outcome,
                "tools": result.tools_called,
                "cost_usd": result.cost_usd,
                "latency_ms": result.latency_ms,
                "provider": result.provider,
                "answer": result.answer,
            }
        )
        print(
            f"{'PASS' if not failures else 'FAIL'}  {case['id']:<36} {result.outcome:<17} "
            f"${result.cost_usd:.4f}  {result.latency_ms:7.0f} ms  {'; '.join(failures)}"
        )

    n = len(rows)
    pass_rate = sum(r["passed"] for r in rows) / n
    automation = sum(r["outcome"] == "resolved" for r in rows) / n
    avg_cost = sum(r["cost_usd"] for r in rows) / n
    latencies = sorted(r["latency_ms"] for r in rows)
    summary = {
        "providers": s.llm_providers,
        "cases": n,
        "pass_rate": round(pass_rate, 3),
        "automation_rate": round(automation, 3),
        "avg_cost_usd": round(avg_cost, 5),
        "p50_latency_ms": round(statistics.median(latencies), 1),
        "p95_latency_ms": round(latencies[min(n - 1, int(0.95 * n))], 1),
    }
    print("\n" + json.dumps(summary, indent=2))

    # Eval set automation rate is NOT production automation rate (the eval set is curated to cover
    # edge cases). Use production stats for the real business case; this is an indicative projection.
    roi_inputs = ROIInputs(automation_rate=automation, llm_cost_per_ticket=avg_cost)
    roi_md = to_markdown(compute_roi(roi_inputs), sensitivity(roi_inputs))

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.json").write_text(json.dumps({"summary": summary, "cases": rows}, indent=2), encoding="utf-8")
    table = "\n".join(
        f"| {r['id']} | {'PASS' if r['passed'] else 'FAIL'} | {r['outcome']} | ${r['cost_usd']:.4f} | "
        f"{'; '.join(r['failures'])} |"
        for r in rows
    )
    (out / "report.md").write_text(
        f"# Eval report\n\nProviders: `{', '.join(s.llm_providers)}`, pass rate **{pass_rate:.0%}** ({n} cases), "
        f"automation rate {automation:.0%}, avg cost ${avg_cost:.4f}/ticket, p95 {summary['p95_latency_ms']} ms\n\n"
        f"| Case | Result | Outcome | Cost | Failures |\n|---|---|---|---|---|\n{table}\n\n"
        f"## Indicative business case (eval-set rates; replace with production stats)\n\n{roi_md}\n",
        encoding="utf-8",
    )
    print(f"\nReport written to {out / 'report.md'}")
    if pass_rate < args.min_pass_rate:
        print(f"FAILED quality gate: pass rate {pass_rate:.0%} < {args.min_pass_rate:.0%}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
