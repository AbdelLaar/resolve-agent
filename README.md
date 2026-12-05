# Resolve: an agentic support-resolution service, built for production

Resolve takes customer-support tickets and **resolves them end to end**. It looks up orders, answers policy questions from a knowledge base (RAG), and issues refunds within policy. It hands off to a human when it should. It runs on **Claude, OpenAI, Gemini on Vertex AI, or an open-source model** behind one routing layer, and ships with the pieces a real deployment needs: guardrails, human-in-the-loop approvals, tracing, metrics, an eval gate in CI, containers, Terraform, and Helm.

It also answers the question the client's CFO will ask: **what is this worth?** The eval harness and production stats feed a cost-per-ticket and payback model.

> **Total cost to build, run, test and deploy: $0.** It runs fully offline out of the box (deterministic mock model, no API keys), uses a real open-source LLM locally through Ollama, can use Gemini's free tier, and is deployed to a real Kubernetes cluster with Terraform + Helm on every push, using free GitHub Actions runners. Paid providers (Claude, OpenAI, Vertex AI) and a Google Cloud deployment are supported, but entirely optional.

---

## Capabilities

| Capability | Where to look |
|---|---|
| Cloud-native API service, containerized, serverless-ready | [`app/main.py`](app/main.py), [`Dockerfile`](Dockerfile), [`infra/terraform`](infra/terraform) (Cloud Run reference) |
| Real Kubernetes deployment on every push: kind + Terraform + Helm, smoke-tested | `e2e-kubernetes` job in [`ci.yml`](.github/workflows/ci.yml), [`infra/terraform-local`](infra/terraform-local) |
| Agentic design: tool use, orchestration, bounded agent loop | [`app/agent/workflow.py`](app/agent/workflow.py), [`app/agent/tools.py`](app/agent/tools.py) |
| Context engineering | [`app/agent/context.py`](app/agent/context.py) |
| RAG (transparent BM25 baseline, upgrade path documented) | [`app/rag/store.py`](app/rag/store.py) |
| Multi-provider abstraction: open-source (Ollama), Gemini, Claude, OpenAI, Vertex AI | [`app/llm/`](app/llm): router with retries, fallback, circuit breaker, cost accounting |
| Guardrails: PII redaction, prompt-injection defence, authorisation in code | [`app/agent/guardrails.py`](app/agent/guardrails.py), [`app/agent/orders.py`](app/agent/orders.py) |
| Human-in-the-loop approvals for risky actions | `issue_refund` in [`tools.py`](app/agent/tools.py), `/v1/approvals` |
| Evals as a CI quality gate | [`evals/`](evals), [`.github/workflows/ci.yml`](.github/workflows/ci.yml) |
| CI/CD with keyless deploys and a canary rollout | [`.github/workflows/`](.github/workflows) |
| Infrastructure as code: Terraform + Helm | [`infra/terraform`](infra/terraform), [`infra/helm/resolve`](infra/helm/resolve) |
| Monitoring and debugging: structured logs, Prometheus metrics, per-run traces | [`app/observability/`](app/observability), [`docs/RUNBOOK.md`](docs/RUNBOOK.md) |
| Business value in CFO terms | [`app/business/roi.py`](app/business/roi.py), [`docs/BUSINESS_CASE.md`](docs/BUSINESS_CASE.md) |
| Full-stack: API plus an operator console UI | [`static/index.html`](static/index.html) |

## Architecture

```mermaid
flowchart LR
    U[Customer / channel] -->|POST /v1/tickets| API[FastAPI service]
    subgraph Resolve service
      API --> G1[Input guardrails<br/>PII redaction, injection flag]
      G1 --> T[Triage<br/>deterministic]
      T --> L{Agent loop<br/>max N steps}
      L -->|tool calls| TOOLS[Tools<br/>search_kb, get_order,<br/>issue_refund, escalate]
      TOOLS --> L
      L --> G2[Output guardrails]
      G2 --> O[Outcome from tool events<br/>resolved, pending approval, escalated]
    end
    L <--> R[LLM router<br/>retry, fallback, circuit breaker, cost]
    R --> OS[Open-source via Ollama] & GM[Gemini] & C[Claude] & OA[OpenAI] & V[Vertex AI] & M[Mock]
    TOOLS --> KB[(Knowledge base<br/>BM25)] & ORD[(Orders / CRM)] & AP[(Approvals queue)]
    O --> DB[(Runs + traces)]
    API --> MET[/metrics/] --> P[Prometheus / Grafana]
    H[Human agent] -->|approve / reject| AP
```

More detail and the design decisions (ADRs) are in [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

## Quickstart (offline, no API keys)

```powershell
# Windows PowerShell (macOS/Linux: python3 -m venv .venv && source .venv/bin/activate)
python -m venv .venv
.\.venv\Scripts\activate
pip install -e ".[dev]"

pytest -q                          # 32 tests
python -m evals.run_evals          # agent eval suite -> evals/results/report.md
uvicorn app.main:app --reload      # open http://localhost:8000
```

In the console, try the example tickets: a small refund that's auto-approved, a large refund that goes to the **Approvals** tab, a prompt-injection attempt, and a ticket containing a card number. Then open **Runs & traces** to see exactly what the model saw and did, and **Business case** to turn the measured numbers into ROI.

## Using real models (free options first)

**Open-source model on your own machine (free, private, offline):**

```powershell
pip install -e ".[all]"
ollama pull qwen2.5:3b                         # ~2 GB; install Ollama from ollama.com first
$env:LLM_PROVIDERS = "ollama,mock"             # chain: try the local model, fall back to the mock
python -m evals.run_evals --out evals/results-ollama
```

**Gemini free tier (strong hosted model, no local compute):** create a key at [aistudio.google.com](https://aistudio.google.com), then:

```powershell
$env:GEMINI_API_KEY = "..."; $env:LLM_PROVIDERS = "gemini,mock"
python -m evals.run_evals --out evals/results-gemini
```

Free-tier prompts may be used by Google to improve its products. That's fine here, because every customer, order and policy in this repo is fictional. Never send real customer data on a free tier: use a paid tier with a data-processing agreement, Vertex AI, or a self-hosted model.

| `LLM_PROVIDERS` value | Cost | Needs |
|---|---|---|
| `mock` | Free | Nothing: deterministic, offline |
| `ollama` | Free | [Ollama](https://ollama.com) + a pulled model (`OLLAMA_MODEL`, default `qwen2.5:3b`) |
| `gemini` | Free tier | `GEMINI_API_KEY` from Google AI Studio |
| `anthropic` | Paid | `ANTHROPIC_API_KEY` (default model `claude-opus-5-5`) |
| `openai` | Paid | `OPENAI_API_KEY`, `OPENAI_MODEL` |
| `vertex` / `anthropic-vertex` | Paid | Gemini / Claude on Vertex AI: `GOOGLE_CLOUD_PROJECT` + `gcloud auth application-default login` |

The paid adapters are implemented and unit-tested for their message conversion, but they're optional. Switching providers is a configuration change validated by the same eval suite.

## Run the production-like stack

```bash
docker compose up --build                        # API + UI on :8080
docker compose --profile monitoring up --build   # + Prometheus :9090, Grafana :3000
```

Deployment options, all free: Docker Compose locally, a local Kubernetes cluster (kind) with Terraform + Helm, and the same deployment running automatically in CI on every push. A Google Cloud Run reference (Terraform + canary deploy workflow) is included for when an account with billing is available. See [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md).

## Project layout

```
app/
  llm/            provider-neutral types, adapters (Claude, OpenAI, Vertex, mock), router, pricing
  agent/          workflow (orchestration), tools, context engineering, guardrails, orders adapter
  rag/            chunking + BM25 retrieval
  observability/  JSON logging, Prometheus metrics, tracing
  business/       ROI / business-case model
  storage.py      runs, traces, approvals (SQLite; Postgres in production)
  main.py         FastAPI app
evals/            eval cases + harness (CI quality gate)
static/           operator console (vanilla JS, no build step)
infra/            terraform-local (kind, $0), terraform (Cloud Run reference), helm chart, prometheus config
docs/             architecture & ADRs, deployment, runbook, business case, stakeholder brief
```

## Known limitations (deliberate, with the production path)

- **SQLite** for runs and approvals is per-instance and ephemeral on Cloud Run. Production uses Postgres (Cloud SQL). See ADR-004.
- **BM25 retrieval** is a baseline. Add embeddings and hybrid search when evals show recall is the bottleneck. See ADR-003.
- **Regex PII detection** is a baseline. Production adds a managed DLP service.
- **Code-graded evals** check behaviour and policy. Add an LLM-as-judge rubric for tone and helpfulness.
- **The mock model** tests the plumbing, not judgement. Quality claims must come from real-model evals.
