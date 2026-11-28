# Subcontract OS — MVP

A subcontract management system for EPC projects that is also a knowledge base. Every subcontract obligation
traces back to the exact main-contract clause and revision it came from, and forward to the evidence that closes it.

> **One subcontractor registry, multiple EPC projects, multiple project-specific subcontracts,
> one traceable chain of contractual and operational evidence.**

This MVP implements the **first vertical slice** of the
[consolidated blueprint](docs/architecture/Subcontract_OS_Consolidated_Blueprint.docx):

```
Main-contract document → source clause → proposed flow-down → human decision → release gate
   → executed baseline → obligation → evidence (review, reject / accept) → traceable closure
```

![Portfolio control](docs/screenshots/A_dashboard.png)

| Release gate blocking a subcontract | Obligation chain of evidence |
|---|---|
| ![Gate](docs/screenshots/B_release_gate_blocked.png) | ![Trace](docs/screenshots/C_obligation_trace.png) |

## What works

| Area | MVP capability | Blueprint ref |
|---|---|---|
| Registry | One legal identity per entity (duplicate detection); project-level eligibility kept separately | §4.1, Step 4 |
| Projects | Projects, main contracts, memberships with project-scoped roles | §4, §9 |
| Document ingestion | Quarantine (type, magic bytes, macros, binary text), SHA-256 object store, duplicate & revision-conflict detection, governing revision set **explicitly** | §5, Step 5 |
| Parsing | DOCX, PDF (page locators), XLSX (cell addresses + formulas + cached values), TXT/MD; clause hierarchy detection | §5.3 |
| Extraction | Notice periods (calendar/working days), percentages, amounts → review queue (accept / edit / reject); embedded-instruction flagging | §5.6, CI-08 |
| Flow-down | Matrix over governing main-contract revisions, 6 dispositions, machine proposal kept apart from human decision | §7 |
| Release gate | Unresolved HIGH-risk rows block release; risk exception only by a separate approver with a recorded reason | §7.2 |
| Lifecycle | DRAFT → … → APPROVED_FOR_EXECUTION → EXECUTED → ACTIVE state machine; segregation of duties | §8.2 |
| Baseline | Frozen on execution (documents, hashes, flow-down, value); changes only via approved amendments | CON-03, AUD-01 |
| Obligations | Generated from approved flow-down using the subcontract treatment, with source wording, trigger, period, due date and evidence required; internal controls kept apart | §6.5, Step 9 |
| Evidence | Submit → review (reviewer ≠ submitter) → reject keeps the obligation open, accept closes it; full trace endpoint | Vertical slice |
| Knowledge query | Permission-filtered, governing-revision-aware retrieval with exact clause-reference boost; contradictions, insufficient evidence and untrusted-content warnings | §6.6 |
| Governance | Append-only audit trail, typed errors, idempotency keys | §9.3, §10 |
| Quality & HSE | Inspection requests against the ITP (result with report, by QA, not the requester); NCRs with approved dispositions, corrective actions and closure evidence — major NCRs hold payment for their BOQ item; HSE register anyone can report to, never deleted, reclassification with history; shared corrective actions; man-hours and KPIs (first-pass acceptance, NCR ageing, TRIR, LTIFR) with stated formulas | §6.2, layer 4A |
| Measurement & payments | Payment terms per subcontract; MB sheets verified by a second person; payment advice from verified measurement, incorporated variations and advance, with retention (capped), advance recovery, GST, TDS and evidenced deductions — every step stored and recalculable; approver ≠ preparer; approved advice goes to accounts, who pay outside the system and upload the receipt (part payments allowed) | §5.4, PAY-01/02/03 |
| Mobilisation & enablers | Checklist generated at execution (standard + discipline pack); evidence verified by a second person, exceptions only by an approver; start of work blocked until mandatory items close; enabler register with readiness evidence, prerequisites and need-by lateness; late enabler → delay event → variation | §5.2, §6.1, WF-02 |
| Variations | Events → variation; notice clock from the subcontract's own clause, late/missing notice held for a recorded legal decision; entitlement with clauses; server-priced items; commercial recommendation and separate approval; contract value changes only by incorporation amendment; forecast and exposure | §5.3, VAR-01/02 |
| Closeout | Punch list (A/B/C, cleared with evidence, verified by a second person); handover dossier from template + discipline pack with independent review; completion and final certificates issued only when their gate checks pass (blocking records listed, snapshot frozen, defects period from the terms); retention released on a normal payment advice against each certificate, once; final account computed from approved records, agreed with the subcontractor's signed acceptance and closed only when everything is paid — the subcontract then closes | §5.2, §5.4, CLO-01..06 |
| Performance scorecard | Measured only from records as of a date by a versioned scoring model: 14 metrics across schedule, quality, HSE (exposure-adjusted), commercial, coordination and closeout, each with formula, sample, records counted and exclusions; thin data is not rated; near misses never scored; reproducible; reviewed by a second person whose recommendation sits beside the score; value-weighted view of a subcontractor across projects for pre-qualification | §6.2, PF-01..05 |
| Dashboard | Portfolio control: unresolved flow-downs, overdue / upcoming obligations, review queue, drill-down | Blueprint §11 |

![Variations](docs/screenshots/F_variations.png)

![Closeout](docs/screenshots/J_closeout.png)

![Performance](docs/screenshots/K_performance.png)

### LLM-agnostic AI layer

Any model can be plugged in from **AI providers** (system administrator): pick a provider from the dropdown
(OpenAI, Anthropic, Azure OpenAI, Gemini, Mistral, Groq, DeepSeek, OpenRouter, Together, LiteLLM gateway,
Ollama, vLLM/TGI, LM Studio or any OpenAI-compatible endpoint), enter its endpoint, model and key, test the
connection, and assign it to **flow-down proposals** and/or **knowledge answers**. Keys are encrypted and never
shown again; RESTRICTED content never leaves for a CLOUD-zone provider; model output is validated and remains a
proposal; any failure falls back to the built-in rules. See [ADR-0002](docs/adr/0002-llm-agnostic-ai-layer.md).

![AI providers](docs/screenshots/E_ai_providers.png)

To try it without keys: `uvicorn seed.mock_llm:app --port 8099`, then register *vLLM / TGI* with
endpoint `http://localhost:8099/v1` and any model name.

Not in the MVP: daily progress reports, permits to work, retention release and final account (Phases 4–5), OCR for scans,
semantic (pgvector) retrieval, the enterprise identity provider, and PostgreSQL/Alembic.
See [ADR-0001](docs/adr/0001-mvp-baseline.md).

## Run it

### 1. PostgreSQL (recommended)

Install PostgreSQL 16 (Windows: `winget install PostgreSQL.PostgreSQL.16`), then from the project folder:

```powershell
# Windows
powershell -ExecutionPolicy Bypass -File scripts\setup_postgres.ps1
```
```bash
# Linux / macOS
scripts/setup_postgres.sh
```

The script asks once for the PostgreSQL superuser password, then:
- creates the role **`scos_app`** with a random **temporary password valid for 30 days** and the database `subcontract_os`;
- writes `.env` (git-ignored) with the connection string;
- installs dependencies, applies the Alembic migrations and loads the demo;
- prints the database password and the **temporary sign-in password** for the demo users.

Rotate the database password before real use (see [ADR-0003](docs/adr/0003-postgresql-and-migrations.md)).
Containers: `SCOS_DB_PASSWORD=<temp> docker compose up -d`.

### 2. Start the app

**Windows:** double-click `start_windows.bat`. **Any OS:** `python -m uvicorn app.main:app` → http://localhost:8000

Without a `.env`, the app falls back to SQLite in `./var` (handy for a quick look; `start_windows.bat` loads the demo).

### 3. Sign in

Every demo user starts with the same **temporary password**, printed by the loader and saved in
`var/INITIAL_CREDENTIALS.txt`. At first sign-in each user must set their own password
(≥ 12 characters, upper/lower case and a digit). Administrators issue temporary passwords for new users in
**Users & access**; `python -m app.cli create-admin` bootstraps an administrator on an empty database.

| User | Role on P-101 | Try |
|---|---|---|
| `anita.contracts` | Contracts manager (drafter) | Flow-down matrix, obligations, evidence |
| `vikram.legal` | Legal reviewer | Decide dispositions, approve governing revisions; decide the late notice on VAR-002 |
| `meera.approver` | Contracts approver | Approve release / risk exception (SC-101-02 is blocked at the gate); approve variations |
| `kabir.commercial` | Commercial manager | Recommend variation VAR-003 for approval |
| `rohan.site` | Construction manager | Enabler register; verify measurement MB-003 |
| `lata.accounts` | Accounts | Accounts queue: pay PA-003 outside the system, then record it with the bank receipt |
| `arjun.qaqc`, `sana.hse` | QA/QC, HSE | Verify the NCR-001 repair and close it (releases the payment hold); HSE register and investigations |
| `dev.audit` | Auditor | Audit trail, traces |
| `priya.coord` | Project coordinator | Add people to the project team |
| `omar.solar` | Member of P-202 only | Cross-project access is denied |
| `sys.admin` | System administrator | Users & access, AI providers |

**Company sign-in (optional, any provider):** an administrator can add Microsoft Entra ID, Google, Okta,
Keycloak or any OpenID Connect provider in **Users & access → Sign-in providers** — no code change. People are
invited by their work e-mail and keep the same account and roles. See
[ADR-0005](docs/adr/0005-pluggable-sign-in-providers.md). To try it locally:
`uvicorn seed.mock_oidc:app --port 8098`, then register issuer `http://localhost:8098`, client ID `scos-demo`,
secret `demo-secret`, and set `anita.contracts`'s e-mail to `anita.desai@demo-epc.example`.

**Directory groups → roles:** on each provider, **Group roles** maps company directory groups (for example
`EPC-Contracts`) to roles globally or on one project. Roles follow group membership at each company sign-in;
manual roles are never changed and `system_admin` always stays local. See
[ADR-0006](docs/adr/0006-directory-group-role-mapping.md). The test provider's people carry demo groups
(`EPC-Contracts`, `P101-Project-Team`, `EPC-Legal`, `EPC-Engineering`).

**Authenticator app (2-step sign-in):** anyone with a password can turn on a 6-digit code from Microsoft/Google
Authenticator in **My sign-in**; administrators can require it for administrators or everyone. Ten one-time
recovery codes cover a lost phone; an administrator can reset it (`python -m app.cli reset-mfa <user>` as a last
resort). Company sign-in is unaffected. See [ADR-0007](docs/adr/0007-authenticator-app-codes.md).

Sessions, lockout, CSRF protection and the password policy are described in
[ADR-0004](docs/adr/0004-authentication.md). All organisations, people and values in the demo are fictional.

## Tests

```bash
python -m pytest -q        # 168 tests: acceptance IDs, variations, mobilisation, payments, quality & HSE, closeout, performance, LLM layer, authentication, sign-in providers, directory groups, authenticator app
SCOS_TEST_DATABASE_URL=postgresql+psycopg://... python -m pytest -q   # same suite on PostgreSQL
```

See [docs/acceptance-traceability.md](docs/acceptance-traceability.md).

## Layout

```
app/
  models.py            authoritative relational model (logical schemas as table prefixes)
  security.py          roles, project scope, classification, permissions
  audit.py             append-only ledger, idempotency
  services/            ingestion · flowdown · lifecycle · knowledge · variations · mobilisation · payments ·
                       assurance (quality and HSE) · closeout · performance
  llm/                 provider catalogue · gateway (5 protocols) · key encryption
  idp/                 sign-in providers and directory-group role mapping
  routers/             one per module (registry, contracts, documents, obligations, variations, mobilisation,
                       payments, assurance, closeout, performance, insight, llm, sso, mfa)
  web/                 internal workspace (vanilla JS, no build)
migrations/            Alembic 0001–0010
seed/                  sample document generator, API-driven demo loader, demo walkthrough passwords
tests/                 acceptance tests (pytest); tests/e2e/ browser walkthrough (see its README)
docs/                  ADRs 0001–0013, acceptance traceability, test-run records, screenshots
```

## Next steps (roadmap)

1. Confirm the ADR-0001 decisions; register the company's sign-in provider and its group mappings (ADR-0005/0006); require authenticator codes for administrators (ADR-0007); backups and restore drill.
2. OCR for scanned contracts; email and batch intake; background worker for processing jobs.
3. pgvector semantic stage; evaluate registered models against the labelled set before assignment.
4. Phase 4–5 modules are complete (variations, mobilisation, payments, quality and HSE, closeout, performance — ADR-0008 to 0013). Remaining roadmap items: daily progress reports, scheduled month-end scorecards, performance-security (bank guarantee) tracking, and a subcontractor portal (Release 2).

Licensed under GPL-3.0 (see `LICENSE`).
