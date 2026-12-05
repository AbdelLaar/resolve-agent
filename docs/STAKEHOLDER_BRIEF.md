# Stakeholder brief: CTO, CFO, CISO

Each executive evaluates the system on different criteria. This brief summarises the position for each and answers the questions they typically raise.

## CTO: "Will this fit our architecture, and can my team own it?"

**Message:** It's a stateless container with a REST API. It deploys to your existing platform (Cloud Run or Kubernetes) with Terraform and Helm, and goes through your CI/CD with an eval gate. It isn't locked to one model vendor.

| Question | Answer |
|---|---|
| What if the model vendor raises prices or has an outage? | The router supports Claude, OpenAI, Gemini, and open-source models. Fallback is automatic, and switching is a config change validated by the eval suite. |
| How do we know a prompt change didn't break something? | Every change runs the eval suite in CI. A pass rate below the threshold blocks the merge. |
| How does it integrate with our systems? | Through tools: thin adapters over your order and CRM APIs (`orders.py`). Most of the project effort is integration, and we scope it explicitly. |
| What does my team need to run it? | Normal service ops (runbook, SLOs, dashboards), plus ownership of the KB content and eval cases. |
| Build vs buy? | Off-the-shelf bots are faster for generic FAQ deflection. Building pays off when resolution needs your systems and your policies (refunds, orders), which is where the savings are. |

## CFO: "What does it cost, what does it return, and how sure are you?"

**Message:** Use the one-slide summary in [BUSINESS_CASE.md](BUSINESS_CASE.md): cost per ticket before and after, payback, the break-even rate, and which inputs are measured versus assumed.

| Question | Answer |
|---|---|
| Where does 45% come from? | Measured on [pilot traffic], not on test data. Here is the sensitivity range. |
| What are the running costs? | Tokens (measured per ticket), cloud, and about 0.25 FTE to maintain. All three are in the model. |
| When do we see cash? | When freed capacity is realised: attrition not backfilled, or fewer seasonal temps. We've applied a 70% realisation rate, and your team should validate it. |
| What can go wrong financially? | Wrong refunds. They're capped: anything above $50 goes to a human, and every action is logged. |

## CISO: "What data goes where, and what can it do if it's attacked?"

**Message:** Least data, least privilege, and containment by design. The model can't take a risky action on its own.

| Question | Answer |
|---|---|
| Does customer data go to the AI vendor? | PII (cards, emails, phones, IBANs) is redacted before any model call, and only first name and tier are sent. Vendor zero-retention or regional processing options can be contracted. Vertex AI keeps traffic inside your GCP organisation. |
| Prompt injection? | Detection is a signal only. The defence is architectural: authorisation and limits are enforced in code, the ticket is marked as untrusted input, and flagged tickets lose auto-approval. A fully jailbroken model can at most *request* a refund that a human reviews. |
| Can it see other customers' data? | No. Order lookups are scoped to the authenticated customer in code. There's an eval case for exactly this. |
| Secrets and access? | Secrets are in Secret Manager, never in git or Terraform state. Each workload gets its own service account with minimal roles. CI uses keyless OIDC (no JSON keys). The container runs non-root with a read-only filesystem. |
| Audit? | Every run stores the redacted input, each model call, each tool call with arguments and results, and the outcome. Approvals record who decided and when. |
| Data residency? | Deployed in `europe-west3` (Frankfurt) by default. Model-provider region options are documented per vendor. |
