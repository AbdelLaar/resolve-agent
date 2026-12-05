# Runbook: operating and debugging Resolve

Write the runbook *before* go-live. The person paged at 3 a.m. may not be you.

## Service level objectives (proposed; agree them with the client)

| SLI | SLO | Where |
|---|---|---|
| Availability (`/healthz` + non-5xx on `/v1/tickets`) | 99.5% monthly | Cloud Run / ingress metrics |
| p95 end-to-end ticket latency | < 20 s | `ticket_latency_seconds` |
| Escalation rate | Alert if > 2× the 7-day baseline | `tickets_total{outcome="escalated"}` |
| LLM spend | Alert at 80% of the monthly budget | `llm_cost_usd_total` + provider billing alerts |

## Useful PromQL

```promql
sum(rate(tickets_total[15m])) by (outcome)                                   # outcome mix
histogram_quantile(0.95, sum(rate(ticket_latency_seconds_bucket[5m])) by (le))
sum(rate(llm_requests_total{outcome="error"}[5m])) by (provider)            # provider errors
sum(increase(llm_cost_usd_total[1d]))                                        # spend per day
sum(increase(guardrail_events_total[1h])) by (kind)                          # PII and injection activity
```

## Debugging a single bad answer

1. Get the `run_id` from the API response, the UI, or the customer complaint (search logs by time and customer).
2. `GET /v1/runs/{run_id}` shows the redacted ticket, every LLM call (provider, model, tokens, cost, stop reason), every tool call with its arguments and result, and the final answer.
3. Classify the failure:
   - **Retrieval**: the right policy wasn't in the `search_knowledge_base` result. Fix the KB content or the retriever, then add an eval case.
   - **Reasoning or instructions**: the right data was there but the model misused it. Adjust the prompt or tool description, then add an eval case.
   - **Tool or data**: the tool returned wrong data. That's an integration bug: fix it and add a unit test.
   - **Policy**: the behaviour was correct but the policy is wrong. That's a business conversation, not an engineering fix.
4. **Always turn the incident into an eval case** in `evals/cases.json`, so it can never silently regress.

## Common incidents

| Symptom | Likely cause | Action |
|---|---|---|
| Spike in `llm_requests_total{outcome="error"}` for one provider | Provider outage or rate limit (429) | The router falls back automatically. Check the provider status page. If it persists, reorder `LLM_PROVIDERS`. |
| All tickets `escalated` with "technical issue" answers | Every provider failing: bad key, expired secret, quota | Check the logs for `all providers failed`. Verify the secret versions and the billing and quota pages. |
| Escalation rate jumps after a deploy | Prompt, model, or KB regression | Roll back the revision (see DEPLOYMENT.md), then reproduce with evals. |
| Cost per ticket jumps | Longer conversations, larger tool outputs, a model change, or cache misses | Compare `input_tokens` per run before and after. Check `MAX_TOOL_RESULT_CHARS` and whether the system prompt changed. |
| Cold-start latency on the first request | Cloud Run scaled to zero | Set `min_instances = 1` (costs roughly one always-on instance). |
| Surge in `guardrail_events_total{kind="prompt_injection"}` | Someone probing the bot | Containment holds (approvals). Review the approval queue. Consider rate-limiting per customer or IP. |

## Logs

Logs are structured JSON with `severity`, `run_id`, `provider`, `outcome`, and `cost_usd`. In Cloud Logging:

```
jsonPayload.run_id="<run_id>"
jsonPayload.message="all providers failed"
```
