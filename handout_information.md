# DocProof — Project Handout

**Purpose:** Give developers, contributors, and coding agents one accurate
reference for DocProof's purpose, current behavior, architecture, technical
stack, limitations, and planned direction.

**Status:** Describes the repository as it currently exists. Implemented
behavior is distinguished from the broader product goal so that plans are not
mistaken for working features.

## 1. Executive summary

DocProof is a local-repository documentation consistency checker. Its current
backend runs deterministic, rule-based checks in four supported areas:

1. Runtime versions
2. Project commands
3. Environment and configuration references
4. API routes

For these areas, it compares recognized documentation statements against
repository files and emits evidence-backed verification contracts. A user can
review a proposed correction, approve it, and request a disk-backed
re-verification.

DocProof does **not** currently determine whether all documentation is true.
It does not discover or understand every claim in arbitrary prose. Its Trust
Score summarizes only the checks its rules generated.

The current frontend submits a local directory path and a list of
repository-relative documentation paths. The backend must be able to access
that directory directly. DocProof does not clone GitHub repositories or switch
the local checkout's branch.

## 2. Product goal and intended user

### Intended user

A developer newly joining an existing software project. They obtain the
project from their team's source—GitHub, GitLab, Bitbucket, an archive, or
another source—and have a local checkout in their development environment.

### Desired outcome

Before relying on setup and technical instructions, the developer should be
able to use DocProof to check whether information in the project's
documentation agrees with the project's actual code, configuration, and
other authoritative repository evidence.

The source from which a developer obtained the project should not matter once
the project is available locally. Provider integration is not required for
this use case: the developer can clone or download the project separately and
point DocProof at that local checkout.

### Important interpretation of “everything”

The long-term goal is to assess the factual technical content of the
documentation files, not merely a hand-picked subset of claim patterns. This
cannot be represented honestly as “everything verified” until DocProof can:

- Discover relevant documentation sources reliably.
- Identify candidate claims and classify which ones it can check.
- Check supported claims against appropriate, traceable repository evidence.
- Mark ambiguous, unsupported, or uncheckable claims as such—not as passes.
- Measure detection quality against representative real repositories.

Even a mature checker should communicate its coverage and limitations rather
than promise absolute correctness.

## 3. Current state versus target state

| Capability | Current implementation | Intended direction |
|---|---|---|
| Project source | Local directory accessible to the backend | Continue to accept local checkouts regardless of their origin |
| Documentation selection | User enters repository-relative paths manually | Discover documentation files automatically, with user review and overrides |
| Documentation formats | Resolver accepts `.md`, `.markdown`, `.rst`, and `.txt` | Add formats only with parsers, tests, and clearly defined behavior |
| Claim checking | Four deterministic categories listed above | Broaden claim coverage incrementally, based on evidence and evaluation |
| Unsupported content | Not enumerated as a claim inventory | Clearly report unsupported or uncheckable candidates without counting them as passes |
| Branch handling | Branch field is informational; no checkout occurs | Keep checkout responsibility explicit, or add a separately scoped provider/worktree feature |
| Verification state | The live API stores runs, contracts, fixes, scope, coverage, and scores in versioned SQLite tables keyed by run; a process-local pointer tracks the latest run | Restore the latest-run lookup and results after restart (A6) |
| AI integration | No IBM Bob or LLM call in the verification pipeline | Optional future discovery aid only; evidence-based checks must remain reviewable |
| User workflow | Setup, scan, review, approve, apply, re-scan | Make first-run onboarding low-friction and reproducible |

## 4. What works today

### Local project verification

The user provides:

- A local project directory path.
- A branch label for display/history; this is not used to change branches.
- One or more documentation file paths relative to the project root.

The backend validates that the project is an accessible directory and that
selected documentation paths exist, have a supported extension, and resolve
inside the project directory. Traversal and paths escaping the root are
rejected.

The currently supported suffixes are defined in
[documentation_sources.py](backend/app/verification/documentation_sources.py).

### Rule-based verification categories

#### Runtime versions

The runtime scanner recognizes selected version statements in documentation
and compares them with project configuration, including package/runtime
configuration such as `package.json`, `setup.cfg`, `.nvmrc`, and
`.python-version`.

The implementation is pattern-based. It does not interpret every possible
version expression, package manager, runtime file, or compatibility policy.
Review
[runtime_agent.py](backend/app/orchestration/subagents/runtime_agent.py)
before relying on a particular syntax or ecosystem being supported.

#### Project commands

The command scanner extracts command examples from supported documentation
patterns and checks for structural inconsistencies such as missing scripts,
modules, entry points, or executables. It is designed to avoid running
documented commands with side effects.

It does not prove that a command succeeds in a clean environment, that
dependencies can be installed, or that the resulting application behaves as
described. See
[commands_agent.py](backend/app/orchestration/subagents/commands_agent.py).

#### Environment and configuration references

The config/environment scanner compares documented variable references with
`.env.example` and searches supported source patterns for variable usage.
Supported source patterns include common Python, JavaScript/TypeScript, and
shell references; this is not a complete parser for every language or
configuration system.

See
[config_env_agent.py](backend/app/orchestration/subagents/config_env_agent.py).

#### API routes

The API-docs scanner compares documented HTTP method/path pairs with FastAPI
route declarations recognized by its source patterns. It is not a general
OpenAPI conformance checker and does not understand every framework, dynamic
route registration pattern, or API behavior.

See
[api_docs_agent.py](backend/app/orchestration/subagents/api_docs_agent.py).

### Evidence, contracts, and fixes

- Each generated `DocumentationContract` records a category, source claim,
  expected/actual information, status, and evidence.
- A failed contract may have a deterministic `FixSuggestion`.
- Approval records a human decision; approval by itself does not change a file.
  The contract's `approvalStatus` stays separate from the fix's mutable
  lifecycle state.
- Fix lifecycle transitions are `proposed -> approved | rejected`,
  `approved -> applying`, and `applying -> confirmed | rolled_back`. Invalid
  transitions return `409` and do not mutate stored state.
- Re-verification accepts only an approved fix. It snapshots the target,
  persists a `running` successor run, records `applying`, applies the change,
  runs a fresh scan, and then confirms or rolls back. Confirmation and rollback
  are terminal. A persistence or verification failure restores the file.
- Each fix records the SHA-256 hash of the target file's raw bytes when the
  suggestion is generated. The hash is checked again at approval and
  immediately before the write. A missing target returns `target_missing`; a
  changed target returns `stale_target`, both as `409`.
- Interrupted `applying` fixes are recovered at startup: a confirmed successor
  completes the origin fix, otherwise the snapshot is restored and the fix is
  marked `rolled_back`.
- The fix lifecycle is implemented across
  [fix_agent.py](backend/app/orchestration/subagents/fix_agent.py),
  [approval_flow.py](backend/app/fixes/approval_flow.py),
  [lifecycle.py](backend/app/fixes/lifecycle.py),
  [runs/lifecycle.py](backend/app/runs/lifecycle.py),
  [runs/reverification.py](backend/app/runs/reverification.py),
  [approve.py](backend/app/api/approve.py),
  [runs.py](backend/app/api/runs.py), and
  [reverify.py](backend/app/api/reverify.py).

## 5. Coverage and Trust Score semantics

Coverage metadata describes:

- Whether paths were explicitly selected or scanners used repository-default
  discovery.
- The explicit selected documentation paths, when available.
- The four supported categories.
- The number of generated contracts per category and their result counts.
- Whether a category had issues, generated checks that all passed, or no
  checkable results.

`generated_results` is a count of contracts emitted by DocProof's rule-based
scanners. It is **not** a count of all claims in the documentation.

The Trust Score currently uses this rule:

- Pass: 1 point
- Warning: 0.5 points
- Fail: 0 points
- Score: earned points divided by generated contracts, multiplied by 100

An empty result set produces a numeric score of `0.0` for formula consistency,
but the UI separately labels the state “No checkable results.” The score is a
descriptive summary of generated checks; it is not a calibrated probability
that documentation is correct.

The builder and formula are in
[coverage.py](backend/app/verification/coverage.py) and
[trust_score.py](backend/app/verification/trust_score.py). The frontend makes
the scope visible with
[CoverageSummary.tsx](frontend/src/components/CoverageSummary.tsx).

## 6. End-to-end workflow

```text
Developer checks out/downloads project locally
        |
        v
Project Setup: local directory + documentation paths + display branch label
        |
        v
POST /runs (or legacy POST /verify) -> validate paths -> persist run as running -> orchestration pipeline
        |
        +--> runtime rules
        +--> command rules
        +--> config/environment rules
        +--> API route rules
        +--> deterministic fix suggestions for failures
        |
        v
Contracts + coverage + trust-score summary
        |
        v
Human reviews a contract and approves or rejects the proposed fix
        |
        v
POST /runs/{run_id}/contracts/{contract_id}/reverify
(or transitional POST /reverify/{contract_id})
        |
        +--> snapshot target + persist running successor run
        +--> apply approved change to local file
        +--> run fresh verification using the stored documentation scope
        +--> keep the change only if the original discrepancy is verified
        +--> persist a successor run; origin run results stay unchanged
        +--> otherwise roll the change back and record rolled_back
```

`POST /runs` (and the transitional `POST /verify`) persists a run with status
`running` before submitting the pipeline. In normal operation the pipeline runs
in a daemon background thread and the request returns `202` with
`Location: /runs/{run_id}`; the frontend can poll `GET /verify/status` or read
`GET /runs/{run_id}`. Tests inject a synchronous executor through
`backend/app/runs/execution.py` instead of relying on pytest detection, and the
legacy `POST /verify` keeps its completed `200` test response shape.

The canonical `POST /runs/{run_id}/contracts/{contract_id}/reverify` is
asynchronous: it returns `202` with `successor_run_id`, `origin_run_id`,
`target_contract_id`, and `Location: /runs/{successor_run_id}`. The successor is
pollable immediately and reports `reverification_outcome` (`confirmed`,
`rolled_back`, or `rollback_failed`) when it finishes. A `rollback_failed`
outcome means file restoration failed: the origin fix remains `applying`, its
backup is retained, and manual intervention is required. The transitional
`POST /reverify/{contract_id}` waits for the same operation and keeps its
synchronous historical completed response shape until the legacy adapters are
removed at the end of A7.

## 7. Architecture

### Backend

- **API layer:** FastAPI route modules under `backend/app/api/`.
- **Domain models:** Pydantic request, contract, summary, coverage, and
  run-record models in `backend/app/core/models.py`. Run-record metadata and
  display-label helpers live in `backend/app/core/run_record.py` and
  `backend/app/core/labels.py`.
- **Orchestration:** `backend/app/orchestration/pipeline.py` calls the four
  verification subagents, builds fixes, and aggregates the result.
- **Verification helpers:** file/path resolution, parsing, evidence building,
  coverage aggregation, and score calculation live under
  `backend/app/verification/`.
- **Fix flow:** deterministic suggestion generation is separate from the
  safe apply/rollback helpers under `backend/app/fixes/`.
- **Storage:** `backend/app/storage/history_db.py` is the source of truth for
  run records, contracts, fixes, coverage, and scores, all scoped by
  `(run_id, contract_id)`. `run_state.py` keeps only the process-local latest
  run pointer and verification context; `db.py` is a test-only seed fixture.

### Frontend

- **Application and routes:** React Router setup in `frontend/src/App.tsx`.
- **Setup and run screens:** `ProjectSetup.tsx` and
  `VerificationRunning.tsx`.
- **API client:** typed HTTP calls in `frontend/src/api/client.ts`.
- **Shared state:** project, contracts, score, and coverage state in
  `frontend/src/context/ContractsContext.tsx`.
- **Coverage and evidence UI:** `CoverageSummary.tsx`, contract detail,
  evidence panel, dashboard, and trust-score views.
- **Types and scoring helpers:** `frontend/src/types.ts` and
  `frontend/src/utils/verification.ts`.

### API surface

The chosen run-scoped routes (ADR
[0001-run-scoped-api.md](docs/adr/0001-run-scoped-api.md)) are:

- `GET /health` — global.
- `POST /runs` — start a run and return `202` with
  `Location: /runs/{run_id}`.
- `GET /runs` — run history list, newest first; defaults to completed runs and
  accepts `status` and `limit` filters.
- `GET /runs/{run_id}` — authoritative run status and public detail.
- `GET /runs/{run_id}/contracts` and
  `GET /runs/{run_id}/contracts/{contract_id}` — run-scoped reads; an ID from
  another run returns `404` rather than falling back.
- `GET /runs/{run_id}/fixes`.
- `GET /runs/{run_id}/trust-score`.
- `POST /runs/{run_id}/contracts/{contract_id}/approve` and
  `POST /runs/{run_id}/contracts/{contract_id}/reject` — exact run-scoped
  decisions returning the public lifecycle state; invalid transitions return
  `409`.
- `POST /runs/{run_id}/contracts/{contract_id}/reverify` — canonical
  asynchronous re-verification (`202` + successor `Location`). It resolves only
  the exact run, contract, and fix with no latest-run fallback.

During the transition, the existing global routes remain **deprecated
adapters** that resolve the most recently created run in the process once, then
use the same per-run store. They are planned for removal at the end of A7,
once the frontend carries `run_id` throughout; `GET /health` remains global.

| Transitional legacy route | Canonical run-scoped replacement |
|---|---|
| `POST /verify` | `POST /runs` (response `Link` targets the created `/runs/{run_id}`) |
| `GET /verify/status` | `GET /runs/{run_id}` (or `GET /runs` when no run exists) |
| `GET /contracts` | `GET /runs/{run_id}/contracts` |
| `GET /contracts/{contract_id}` | `GET /runs/{run_id}/contracts/{contract_id}` |
| `GET /fixes` | `GET /runs/{run_id}/fixes` |
| `GET /trust-score` | `GET /runs/{run_id}/trust-score` |
| `POST /approve/{contract_id}` | `POST /runs/{run_id}/contracts/{contract_id}/approve` |
| `POST /reject/{contract_id}` | `POST /runs/{run_id}/contracts/{contract_id}/reject` |
| `POST /reverify/{contract_id}` | `POST /runs/{run_id}/contracts/{contract_id}/reverify` |
| `GET /history` | `GET /runs` |

Every legacy adapter response, including error responses, includes these
headers:

- `Deprecation: @1797897600` — an Item Structured Field Date per RFC 9745,
  representing `2026-12-22T00:00:00Z`, when this deprecation took effect.
- `Link: <canonical-path>; rel="successor-version"` — per RFC 5829, pointing
  to the canonical replacement route. When the adapter has resolved or created
  a run, the path includes that run's ID; when no run exists, it points to the
  `/runs` collection rather than inventing a run ID.

No `Warning` header is emitted because RFC 9111 §5.5 obsoletes that header
field. Data routes return an explicit `404` when no run exists in the process
rather than seeded or stale results; `GET /verify/status` reports `idle` (or the
last validation error) because the frontend polls it before a run starts.
Unexpected legacy handler failures are logged and return a generic `500`
response with both headers, without exposing exception details.
Legacy approve/reject delegate to the same lifecycle rules, while still allowing
seeded contracts without a stored fix to record a decision. Legacy
re-verification waits for the same crash-safe operation, creates a successor
run, which becomes the latest run for subsequent adapter calls, and keeps its
historical completed response shape. Legacy `POST /verify` preserves its `202`
with `Location` behavior in asynchronous operation. The canonical routes do not
emit the legacy deprecation headers.

The route implementations are in `backend/app/api/`. See
[main.py](backend/app/main.py) for router registration and application setup.

## 8. Technical stack

### Backend

- Python
- FastAPI
- Pydantic v2
- Uvicorn
- SQLite for verification history
- pytest for tests

Dependencies are declared in `backend/requirements.txt`. The latest documented
test run used Python 3.12.16; that is a validation fact, not a declaration that
all other Python versions are certified.

### Frontend

- React 18
- TypeScript
- Vite
- React Router 6
- Plain CSS
- Node's built-in test runner for current logic tests

Dependencies and scripts are declared in `frontend/package.json` and
`frontend/package-lock.json`.

### External services and models

The current verification pipeline does not call IBM Bob, an LLM provider, or a
remote repository provider. The “IBM Bob 2.0 Hackathon” text in the setup UI
is branding, not a model integration.

## 9. Storage and operational behavior

- The live API no longer seeds a contract store at startup. `POST /runs` (and
  transitional `POST /verify`) persists a `RunRecord` with status `running` in
  SQLite before executing the pipeline, then stores contracts, fixes, summary,
  score, and coverage under that run's ID. Pipeline failures are recorded as
  `failed` with a safe public error; public run views omit absolute repository
  paths.
- A `RunRecord` model and safe metadata helpers provide internal repository path,
  redacted display label, optional Git `HEAD` revision, documentation scope,
  lifecycle status/error, results, and timestamps. `to_public_dict()` is the
  serialization boundary for public output; `model_dump()` remains internal.
- SQLite has versioned `runs`, `contracts`, and `fixes` tables linked by
  `run_id`, with primary key `(run_id, contract_id)` for contracts and fixes.
  `PRAGMA user_version` tracks the schema (currently version 3).
- Schema v3 adds `origin_run_id`, `target_contract_id`,
  `reverification_outcome`, and `reverification_reason` to runs; and
  `lifecycle_state`, `lifecycle_reason`, `target_file_hash`, and
  `backup_content` to fixes. Migration preserves all existing runs, contracts,
  fixes, and decisions. Legacy approved/rejected fixes keep their decision in
  the new lifecycle state; no lineage or hash is invented for old rows.
- A version-0 history database is migrated by copying its existing
  `history_runs` rows into `runs` without deleting the original rows.
  Version-1 compatibility rows with no saved documentation list are migrated to
  an explicit unknown-scope value. A version-2 fixture covers the A4a-to-A4b
  upgrade.
- Startup initializes the schema and recovers interrupted `applying` fixes. A
  confirmed successor completes the origin fix; otherwise the recorded backup
  restores the file and the fix is marked `rolled_back` with reason
  `interrupted`.
- The canonical run-scoped read routes are implemented. The frontend does not
  carry a `run_id` yet (A7); transitional global routes resolve the latest run
  in the process through `run_state.py`. Re-verification creates a successor
  run and makes it the latest run, so adapter reads follow the fresh result
  while the origin run's stored results remain unchanged.
- Restart restoration is not complete yet: the latest-run pointer and
  verification context are process-local, so after a restart the run data is
  durable but the legacy adapters do not automatically find it. That is A6.
- Each run's public view is safe to expose, but persisted internal
  `repository_path` values remain in SQLite for server-side operation. The
  legacy history response uses a redacted repository folder label; its optional
  repository filter still matches the internal absolute path. Migrated legacy
  records have `documentation_scope: "unknown"` because the old schema did not
  record which documentation files were checked.
- Malformed JSON in persisted history records raises an explicit read error
  rather than being silently replaced with empty/default values.
- Verification history is stored in SQLite at
  `backend/.docproof/history.db` by default. `DOCPROOF_HISTORY_DB` can override
  the database path.
- The API still tracks the most recent run per process for legacy adapters; it
  is not a multi-user or multi-run job service and has no worker pool, queue, or
  cancellation.

These are material limitations for shared deployments and onboarding history.
DocProof is currently best treated as a local development/demo tool, not a
multi-user hosted service.

## 10. Repository path and file map

### Root

- `README.md` — setup, current behavior, and coverage explanation.
- `technical_findings.md` — chronological engineering findings and validation
  notes from prior implementation tasks.
- `handout_information.md` — this high-level project handout.
- `sample_repo/` — bundled local example used by the demo and backend tests.

### Backend paths

- `backend/app/main.py` — FastAPI app, lifecycle, CORS, and router registration.
- `backend/app/core/models.py` — API and domain models.
- `backend/app/core/run_record.py` — run metadata helpers (redacted repository
  label, Git revision capture, record factory).
- `backend/app/core/labels.py` — cross-platform, display-only repository label
  derivation.
- `backend/app/core/config.py` — application configuration and CORS origins.
- `backend/app/api/` — HTTP endpoints.
- `backend/app/orchestration/pipeline.py` — end-to-end verification pipeline.
- `backend/app/orchestration/subagents/` — runtime, command, config/env,
  API-doc, and fix rule modules.
- `backend/app/verification/documentation_sources.py` — selected path
  validation.
- `backend/app/verification/coverage.py` — generated coverage metadata.
- `backend/app/verification/trust_score.py` — Trust Score formula.
- `backend/app/verification/doc_parser.py` — rule-oriented documentation
  parsing helpers.
- `backend/app/verification/evidence_builder.py` — contract/evidence support.
- `backend/app/fixes/approval_flow.py` — patch application, raw-byte writes,
  target hashing, snapshots, and rollback.
- `backend/app/fixes/lifecycle.py` — fix lifecycle transition table and domain
  errors.
- `backend/app/storage/db.py` — immutable seed fixtures for legacy unit tests
  (not used by the live API).
- `backend/app/storage/history_db.py` — versioned SQLite source of truth for
  runs, contracts, fixes, history rows, and schema migrations.
- `backend/app/storage/run_state.py` — process-local latest-run pointer and
  verification context.
- `backend/app/runs/execution.py` — injectable thread/synchronous executors.
- `backend/app/runs/service.py` — run validation, creation, execution, and
  target-hash capture.
- `backend/app/runs/lifecycle.py` — run-scoped approve/reject decisions.
- `backend/app/runs/reverification.py` — asynchronous crash-safe
  re-verification, confirmation/rollback, and startup recovery.
- `backend/tests/` — API, pipeline, scanner, coverage, fix, history, and
  storage-migration tests.
- `backend/tests/fixtures/history_schema_v0.db` — version-0 history database
  used to test the schema upgrade.
- `backend/tests/fixtures/history_schema_v2.db` — A4a-era schema database used
  to test the version-3 upgrade and decision preservation.

### Frontend paths

- `frontend/src/App.tsx` — page routes.
- `frontend/src/pages/` — setup, verification, dashboard, contracts, fixes,
  issues, history, and trust-score pages.
- `frontend/src/components/` — shared UI, coverage, evidence, and contract
  components.
- `frontend/src/api/client.ts` — backend HTTP client.
- `frontend/src/context/ContractsContext.tsx` — application verification
  state.
- `frontend/src/types.ts` — TypeScript API/domain types.
- `frontend/src/utils/verification.ts` — summary, score, filtering, and
  fallback coverage helpers.
- `frontend/src/utils/verification.test.ts` — current frontend logic tests.
- `frontend/src/styles/globals.css` — application styles.

### Path semantics

- The repository path is an absolute or resolvable local directory path from
  the backend process's perspective.
- The user-selected documentation paths are relative to that repository root.
- Code and configuration files are evidence sources; they are not required to
  be selected as documentation.
- A selected documentation path must resolve inside the repository root.
- The branch text is metadata only; the working tree already on disk is what
  DocProof scans.

## 11. Running and validating locally

### Start the backend (Windows PowerShell)

```powershell
Set-Location backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m uvicorn app.main:app --reload
```

Backend API: `http://localhost:8000`.

### Start the frontend (separate terminal)

```powershell
Set-Location frontend
npm install
npm run dev
```

Frontend: normally `http://localhost:5173`.

If frontend and backend origins differ, configure
`VITE_API_BASE_URL=http://localhost:8000` in the frontend environment.
`CORS_ORIGINS` configures backend allowed origins.

The backend must be able to access the local repository path. A frontend
browser path is not a folder upload and does not grant filesystem access to a
backend running on another machine.

### Validation commands

Backend, from `backend/`:

```powershell
python -m pytest
```

Frontend, from `frontend/`:

```powershell
npm run test:logic
npm run typecheck
npm run build
```

Latest validation recorded in `technical_findings.md`:

- Backend: 715 tests passed (A4c full suite).
- Frontend: not re-run for A4c because no frontend files changed; the last
  recorded run before A4c had 11 logic tests passed, typecheck passed, and
  production build passed.

These checks do not replace a live browser-to-backend workflow test or prove
scanner accuracy on arbitrary external projects.

## 12. Limits and risks

### Functional limits

- Only four claim categories are supported; arbitrary statements are not
  semantically checked.
- Rule patterns can miss valid claims or misread unusual formatting.
- Zero generated results means “no checkable results from these rules,” not
  “documentation is correct” or “the files contain no factual claims.”
- Selected paths determine documentation claim sources. Repository code and
  configuration are scanned separately as evidence.
- Repository-default discovery records the scope mode, but current coverage
  metadata does not enumerate every file the default scanners discovered.
- Default documentation discovery is not identical across all scanner modules;
  explicit selected paths are preferable for reproducible runs.
- API implementation discovery expects FastAPI route patterns and looks for a
  `backend/` directory in the project or a sibling `backend/`. If that source
  cannot be found, documented endpoints may appear unmatched; this is not proof
  that another framework or differently structured API lacks those routes.
- Supported file suffixes do not mean every parser supports all semantics in
  every format equally.
- The score formula is deterministic but not calibrated against real-world
  documentation correctness.
- Run scope, results, and coverage are stored per run, but the process-local
  latest-run pointer and verification context do not survive a backend restart
  yet (A6). The frontend still uses global routes rather than `run_id` (A7).
- The backend has no authentication or tenant isolation. Do not expose it to
  untrusted networks: verification accepts local paths accessible to the
  backend, and approved re-verification can modify a target file inside the
  selected repository.
- A local verification may take longer on large repositories; performance
  bounds and representative large-repository benchmarks are not yet established.

### Trust and safety principles

- Treat a pass as “this generated rule-based check passed,” not as a guarantee
  about the whole document.
- Preserve evidence and source locations so developers can independently
  inspect results.
- Unsupported or ambiguous findings must not be reported as passes.
- Suggested fixes require human approval and fresh re-verification.
- Keep path validation and patch target validation inside the repository root.
- Do not add a model as an authority for truth. If AI is later used to discover
  candidate claims, its output must be traceable to repository evidence and
  must not bypass deterministic checks or human review.

## 13. Recommended scope expansion

Work in increments, keeping a clear distinction between implemented behavior
and product intent.

### Phase A — Make current runs durable and reproducible

1. Persist a verification run record containing repository identity, checkout
   revision/commit when available, selected or discovered documentation scope,
   coverage, contracts, fixes, and timestamps.
2. Associate status and result requests with a run ID rather than one global
   in-process “latest run.”
3. Restore coverage and results correctly after backend restart; never derive
   selected scope from a project form and attach it to unrelated seeded/stale
   contracts.
4. Persist the scope with history so a new developer can understand what the
   score represents.

### Phase B — Improve first-run onboarding

1. Discover documentation files from repository conventions and supported
   formats; show the discovered list for confirmation/editing.
2. Exclude generated/vendor/build directories and define symlink/ignore-file
   behavior.
3. Explain that users should check out the project locally before scanning.
4. Add a CLI or documented headless command for onboarding scripts and
   optional CI use.
5. Keep remote provider support as a separate feature; if added, use safe,
   explicit checkout behavior and never silently switch a user's working tree.

### Phase C — Expand the claim inventory responsibly

1. Define a claim taxonomy and evidence sources for each candidate category.
2. Add a claim inventory with source file/line, category, checkability, and
   result state.
3. Mark each claim as checked, unsupported, ambiguous, or not checked. Never
   equate “not recognized” with pass.
4. Prioritize onboarding-critical facts: setup prerequisites, install/run/build
   instructions, versions, scripts, environment variables, ports, API
   endpoints, test commands, configuration keys, and deployment steps.
5. Add parsers for new languages/formats only with fixtures and an explicit
   supported-syntax contract.

### Phase D — Measure checker quality

1. Create a labelled corpus of varied public/open-source and controlled
   fixtures, with expected findings and evidence.
2. Measure precision, recall, and unsupported/ambiguous rates per category.
3. Set acceptance thresholds before broadening rules; favor high precision
   where false accusations could harm developer trust.
4. Add each discovered false positive/negative as a regression test.
5. Review user feedback and false reports before promoting a new rule to
   supported status.

### Phase E — Production readiness and scale

1. Benchmark small, medium, and large repositories; define time and memory
   budgets.
2. Add scan limits, cancellation, progress reporting, and bounded concurrency
   where measurements show they are needed.
3. Add authentication/authorization, isolation, audit logging, and secure
   deployment guidance before any shared or hosted deployment.
4. Run automated end-to-end browser tests against a real local backend.
5. Document supported platforms, file formats, parser limitations, API
   compatibility, and upgrade/migration behavior.

## 14. Definition of done for the current four-category scope

The current scope can be called complete when all of the following hold:

- The supported syntax, evidence sources, and result semantics are specified
  for all four categories.
- A representative labelled corpus demonstrates agreed precision and recall
  targets independently for each category.
- Every regression discovered in that corpus has a test.
- Selected-file coverage, no-result behavior, and re-verification scope are
  accurate and durable across refresh/restart.
- Fixes are safe, human-approved, applied only inside the repository, and
  confirmed by a fresh scan; failures restore the original file and state.
- A live end-to-end onboarding workflow succeeds on varied local project
  layouts and supported documentation formats.
- Large-repository behavior has measured bounds, and the UI reports progress
  or errors rather than stale/success-shaped results.
- User-facing language consistently limits claims to generated checks.
- Setup, troubleshooting, and supported limitations are documented and kept
  aligned with the implementation.

Completion of these criteria means “reliable for its declared rule-based
scope.” It still does not mean every sentence in every possible document has
been proven true.

## 15. Contributor and agent working conventions

- Read this handout, `README.md`, and the directly relevant code/tests before
  proposing or making changes.
- Preserve unrelated work in a dirty worktree; inspect status and diffs before
  editing.
- Make small, modular changes in the responsible layer:
  - parsers/check logic in the relevant subagent,
  - aggregation in the pipeline/coverage builder,
  - API transport in the corresponding router/model,
  - UI behavior in shared types/context/components/pages.
- Add focused tests for introduced behavior and regression cases; avoid
  tests that merely restate constants.
- Run the smallest relevant tests first, then the backend suite and frontend
  logic/typecheck/build when appropriate.
- Never label a claim passed unless a supported check ran and evidence supports
  it. Report unknowns and limitations explicitly.
- Update this handout when product scope, architecture, stack, operational
  behavior, or release criteria change. Keep implementation history and
  validation details in `technical_findings.md`.
- Do not add credentials or send private repository contents to third-party
  services without explicit authorization.

## 16. Glossary

- **Documentation source:** A selected documentation file from which DocProof
  extracts supported claim patterns.
- **Evidence source:** Repository code/configuration used to assess a
  documentation claim.
- **Contract:** One generated verification result with a claim, evidence,
  expected/actual values, and status.
- **Generated result/check:** A contract emitted by one of the implemented
  rules; not a count of every statement in the document.
- **Coverage:** Metadata describing selected/discovered documentation scope
  and generated results by supported category.
- **No checkable results:** No contract was generated by the current rules for
  that category; it is neither a pass nor proof that no factual claims exist.
- **Re-verification:** A fresh scan after a human-approved change has been
  applied to the local repository.
- **Local checkout:** A working copy already present on disk, regardless of
  where/how it was obtained.
