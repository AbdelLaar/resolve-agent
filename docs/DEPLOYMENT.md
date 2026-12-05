# Deployment

The same container image runs everywhere. Only configuration differs. All of the paths marked **$0** need no paid account of any kind.

| Target | Cost | What it proves | How |
|---|---|---|---|
| Local Python | $0 | The app works | `uvicorn app.main:app --reload` |
| Docker Compose | $0 | Containerised, production-like stack | `docker compose up --build` |
| Local Kubernetes (kind) via Terraform + Helm | $0 | Real IaC and Kubernetes deployment | Section 3 |
| **CI: Kubernetes e2e on every push** | $0 (public repo) | The deployment is automated and tested, not just written | Automatic, `ci.yml` |
| Google Cloud Run | Needs a billing account | The serverless cloud pattern | Section 5 (optional) |

## Lean setup (under 1 GB of local disk)

You only need **Git** and **Python** locally. All the heavy parts run on GitHub's free runners on every push:

| Heavy part | Local cost if installed | Runs for free in |
|---|---|---|
| Docker image build | Docker Desktop + WSL: ~8-15 GB | `ci.yml` → `e2e-kubernetes` / `image` |
| Kubernetes deploy (kind + Terraform + Helm) | Needs Docker | `ci.yml` → `e2e-kubernetes` |
| Open-source LLM evals | Ollama + model: ~2.5 GB | `evals-oss.yml` (Actions tab → Run workflow) |

For a real model locally without any download, use the Gemini free tier (`LLM_PROVIDERS=gemini`). Optional small extras: Terraform and Helm (~150 MB together) let you run `terraform fmt/validate` and `helm lint/template` locally without Docker.

## 0. Prepare an 8 GB Windows laptop (only if you install Docker)

Docker Desktop runs inside WSL2, which by default may take half your RAM. Cap it by creating `C:\Users\<you>\.wslconfig`:

```ini
[wsl2]
memory=3GB
processors=2
```

Then run `wsl --shutdown` and start Docker Desktop again. Run one heavy thing at a time: Docker **or** a local Kubernetes cluster **or** an Ollama model. The heavy Kubernetes testing also runs for free in CI, so you never *need* it locally.

## 1. Push to GitHub (CI starts immediately)

Create a **public** repository on GitHub. Actions minutes are free and unlimited for public repos.

```bash
git init && git add . && git commit -m "Initial commit: Resolve agent service"
git branch -M main
git remote add origin https://github.com/<you>/resolve-agent.git
git push -u origin main
```

The `ci` workflow runs lint and format checks, the tests, the evals, Terraform and Helm validation, and a **full Kubernetes deployment**. That means it creates a kind cluster, `terraform apply`s the Helm chart, and calls the API through the Kubernetes Service. On `main` it also publishes the image to GitHub Container Registry (free for public images).

Optional, free: add the repository secret `GEMINI_API_KEY` (from Google AI Studio) to also run real-model evals on every push. Trigger the **evals-open-source-model** workflow from the Actions tab to evaluate an open-source model (Ollama) on GitHub's runner.

## 2. Docker Compose

```bash
cp .env.example .env
docker compose up --build                         # http://localhost:8080
docker compose --profile monitoring up --build    # + Prometheus :9090, Grafana :3000
```

To use Ollama from inside Docker, run Ollama natively on Windows and set `OLLAMA_BASE_URL=http://host.docker.internal:11434/v1` and `LLM_PROVIDERS=ollama,mock` in `.env`.

## 3. Local Kubernetes with Terraform + Helm ($0)

```bash
kind create cluster --name resolve
docker build -t resolve-agent:dev .
kind load docker-image resolve-agent:dev --name resolve

cd infra/terraform-local
terraform init
terraform plan         # read it: what will be created?
terraform apply
kubectl -n resolve get pods
kubectl -n resolve port-forward svc/resolve-resolve 8080:80     # http://localhost:8080
```

Useful checks:
- Change `llm_providers` or the chart's `replicaCount`, `terraform plan` again, and read the diff.
- Run `kubectl -n resolve delete pod <name>` and watch Kubernetes replace it.
- Run `helm -n resolve history resolve` to see the releases.

Clean up with `terraform destroy`, then `kind delete cluster --name resolve`.

## 4. Optional: a public live demo

A hosted demo lets reviewers try the console without installing anything. Free hosting options for a Docker web app change often, so check current terms before choosing one. At the time of writing, Hugging Face Spaces (Docker SDK) offers free CPU hosting. Deploy it with `LLM_PROVIDERS=mock`, or `gemini,mock` with your key stored as a Space secret. Set `API_KEYS` so strangers can't burn your free Gemini quota, then link the demo from the README.

## 5. Optional: Google Cloud Run (cloud reference)

`infra/terraform` and `.github/workflows/deploy.yml` implement a production cloud deployment: Artifact Registry, Secret Manager, a least-privilege service account, Cloud Run with probes and autoscaling, keyless CI auth (Workload Identity Federation), and a canary rollout. Google Cloud requires a billing account (card) even for its free tier, so this path is **not required** for the project. The deploy workflow stays inert until you set the `GCP_PROJECT_ID` repository variable.

If you do use it later: set a **budget alert** first, use `min_instances = 0`, and run `terraform destroy` when you're done.

```bash
cd infra/terraform
cp example.tfvars prod.tfvars        # edit project_id and github_repo
terraform init && terraform plan -var-file=prod.tfvars && terraform apply -var-file=prod.tfvars
```

Then add the `terraform output` values to GitHub: the variables `GCP_PROJECT_ID` and `GCP_REGION`, and the secrets `GCP_WORKLOAD_IDENTITY_PROVIDER` and `GCP_SERVICE_ACCOUNT`.
