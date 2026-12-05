# Business case and ROI model

Engineering metrics (*accuracy*, *latency*) only matter to finance once they're expressed as **cash, payback, and risk**. This document defines how the model makes that translation, and which inputs are measured versus assumed.

## The model (`app/business/roi.py`)

```
baseline cost        = tickets × human cost per ticket
labour saved         = (automated tickets × human cost  +  escalated tickets × human cost × efficiency gain) × realisation rate
run cost             = tickets × LLM cost per ticket  +  platform cost
net monthly savings  = labour saved − run cost
payback (months)     = implementation cost ÷ net monthly savings
break-even rate      = automation rate at which net monthly savings = 0
```

## Default scenario (illustrative: replace with the client's numbers)

| Input | Value | Source |
|---|---|---|
| Monthly tickets | 20,000 | Client data (helpdesk export) |
| Fully loaded cost per human-handled ticket | $6.50 | Client finance: salary + overhead ÷ tickets handled |
| Automation rate | 45% | **Measured**: pilot / production `/v1/stats` |
| LLM cost per ticket | $0.03 | **Measured**: `llm_cost_usd_total ÷ tickets_total` |
| Platform + maintenance | $6,000 / month | Cloud bill + ~0.25 FTE to run and improve |
| Implementation | $150,000 one-time | Statement of work |
| Realisation rate | 70% | Agreed with finance: how freed hours become cash |
| Escalation efficiency gain | 0% | Upside, claimed only once measured |

**Result:** cost per ticket goes from $6.50 to $4.78. Net savings are **$34,350/month**, payback is **4.4 months**, year-1 net is $262k, and break-even automation is **7%**.

Run it yourself: `python -m app.business.roi --automation-rate 0.35 --monthly-tickets 8000`

## Modelling principles

1. **Separate measured from assumed.** Label every input. Measured inputs come from evals and the pilot. Assumptions come from the client's own finance team, not from the delivery team.
2. **Use all-in costs.** Include tokens, infrastructure, monitoring, *and the people* who maintain prompts, evals, and the knowledge base. Leaving out run costs is the fastest way to lose credibility.
3. **Don't count freed hours as cash.** Hours turn into money only through not backfilling attrition, cutting overtime or temps, or redeploying people to revenue work. That's what the realisation rate captures. Ask finance which mechanism applies.
4. **Show the downside.** The sensitivity table and the break-even rate answer "what if it only automates 20%?" before they ask. A business case that only works in the optimistic scenario isn't a business case.
5. **Be careful with eval-set rates.** The eval set is deliberately full of edge cases, so its automation rate is *not* the production rate. Run a pilot on real traffic (shadow mode first, then a percentage of live tickets) to get the number that goes into the business case.
6. **Account for risk as a cost.** What does a wrong refund or a wrong answer cost? Approval thresholds turn an open-ended risk into a bounded, reviewable one.

## Value beyond cost (mention it, but don't put it in the payback maths unless measured)

- 24/7 coverage, and time to first response going from hours to seconds
- Absorbing seasonal peaks without temporary hiring
- Consistent policy application, and an audit trail for every decision
- Better data: intents and failure reasons become measurable (`tickets_total{intent=...}`)

## One-slide summary template

> **Ask:** $150k implementation, $6k/month to run.
> **Return:** $34k/month net savings at the measured 45% automation. Payback is 4.4 months. The case breaks even at 7% automation, so the downside is limited.
> **Risk controls:** refunds above $50 need human approval. Data leaving the perimeter is PII-redacted. Every decision is traced and auditable.
> **Next step:** 4-week pilot on 10% of email tickets, with success defined as ≥ 35% automation and CSAT no worse than baseline.
