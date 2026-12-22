# Technical Findings — Real Re-verification

## Problem and root cause

DocProof could report a suggested fix as applied and verified without ever
writing it to the repository:

1. `app/orchestration/pipeline.py` auto-approved every generated fix and ran
   `reverification_agent.run(...)`, which patched contracts in memory, marked
   them `pass` / `reverified=True`, and calculated `trust_score_after` from
   those synthetic contracts.
2. `app/api/approve.py` also registered a second `POST /reverify/{contract_id}`
   route. Because the approval router was registered before the real
   re-verification router, that route shadowed the endpoint that applies the
   file patch and re-scans the repository. It simply flipped the stored contract
   to `pass` and `reverified=True`.
3. `app/api/verify.py` published the synthetic `trust_score_after` and fell back
   to the initial trust score, so clients could see a post-fix score before any
   fix had been applied.
4. The real re-verification route returned success when it could not identify a
   matching fresh finding, and did not restore in-memory state if persistence
   failed after the file was changed.
5. Matching only by area and source location could accept an unrelated passing
   claim that happened to occupy the same line after an edit.

## Implementation steps completed

1. **Traced the lifecycle and route order**
   - Confirmed `approve.router` was included before `reverify.router` in
     `app/main.py`, shadowing the real endpoint.
   - Identified all consumers of `PipelineResult.reverification`,
     `trust_score_after`, and `reverified`.

2. **Removed automatic, synthetic re-verification**
   - `app/orchestration/pipeline.py` no longer approves fixes, applies them,
     re-scans, or computes a post-fix score. `reverification` and
     `trust_score_after` default to `None`.
   - `app/orchestration/subagents/reverification_agent.py` was reduced to a
     read-only scan helper. The in-memory `_apply_fixes` and optimistic
     `_merge_results` logic were removed. The `ReverificationResult` model is
     retained only as an optional result shape; the initial pipeline never
     produces it.
   - `app/api/verify.py` no longer publishes a synthetic or fallback post-fix
     score; `GET /verify/status` returns `trust_score_after: null` for the
     initial run.

3. **Kept one canonical re-verification endpoint**
   - Removed `POST /reverify/{contract_id}` from `app/api/approve.py`.
   - Approval and rejection now only update `approvalStatus` / `approved`; they
     do not write files, change `status`, or set `reverified`.

4. **Made real re-verification authoritative** (`app/api/reverify.py`)
   - Requires an existing contract, approved state, stored fix, and valid
     verification context.
   - Applies the fix through the existing safe patch flow.
   - Re-runs the verification pipeline against the changed files.
   - Matches the original finding by area and source file, and also requires
     identity through the original contract ID, original claim, or a claim line
     added by the approved diff. A source location by itself cannot verify a
     finding; ambiguous or unrelated candidates fail closed.
   - Rolls the file back on still-failing results, score regression, matching
     ambiguity, or verification exceptions.
   - Snapshots contracts and fixes before the attempt and restores them if
     persistence fails.
   - Persists fresh contracts/fixes and one `reverify` history entry only on
     success, marking only the matching fresh contract as approved and
     reverified.
   - Returns the full fresh contract shape plus `verified_from_disk`,
     `file_changed`, `verified_contract_id`, `trust_score_before`,
     `trust_score`, and fresh evidence.

5. **Updated API behavior documentation in code**
   - Docstrings in the pipeline, approval router, re-verification endpoint, and
     verification status endpoint now describe the real lifecycle:
     suggested → approved → applied and verified from disk.

## Resulting fix lifecycle

1. `POST /verify` scans the repository and creates contracts plus fix
   suggestions. Nothing is approved, applied, or reverified.
2. Contracts remain `pending` with `approved=False`, `reverified=False`.
3. `POST /approve/{id}` records approval only.
4. `POST /reverify/{id}` (single canonical route) applies the stored fix,
   re-scans the changed files, rolls back on failure, and persists only a
   successful fresh result.
5. Initial verification and status polling publish `trust_score_after: null`.
   After step 4 succeeds, the re-verification response reports the fresh
   `trust_score`.

## Tests added or updated

- `backend/tests/test_pipeline.py`
  - Initial runs have `reverification is None` and `trust_score_after is None`.
  - Contracts from initial verification are never approved or reverified.
  - Serialized output contains no fabricated post-fix state.

- `backend/tests/test_reverification_agent.py`
  - Rewritten around the read-only scan helper.
  - Confirms scans never approve/reverify contracts and do not write files.

- `backend/tests/test_api.py`
  - Initial `/verify` does not auto-approve or reverify persisted contracts.
  - `/verify/status` does not substitute the initial score for a post-fix score.
  - Asserts exactly one `POST /reverify/{contract_id}` route is registered.
  - Approval alone does not write the file, change contract status, or change
    the trust score.
  - Re-verification rejects missing stored fixes and missing context.
  - Successful re-verification changes the file, returns disk-backed fields, and
    persists exactly one reverified contract plus a `reverify` history run.
  - Fresh-scan failure (409), missing/ambiguous fresh match (409), and
    fresh-scan exception (500) all restore the file and leave stored
    contracts/history unchanged.
  - A passing but unrelated contract at the original source location is
    rejected; the file and stored state are restored.

- `backend/tests/test_approval_flow.py`
  - Existing safe apply/rollback coverage continues to pass unchanged.

- `backend/test_sample_repo_pipeline.py`
  - Updated the manual smoke script to assert the new initial-run lifecycle:
    no approvals/reverifications and no post-fix state.

## Validation commands and outcomes

A local virtual environment was created because the Windows Store `python`
alias was not usable:

```powershell
cd backend
uv venv .venv
uv pip install -r requirements.txt
$env:PATH = "$PWD\.venv\Scripts;$env:PATH"

python -m pytest tests/test_pipeline.py tests/test_reverification_agent.py tests/test_api.py tests/test_approval_flow.py
# 139 passed

python -m pytest
# 604 passed
```

## Known limitations and follow-up work

- Contract IDs are content hashes. A successful fix may change the fresh
  contract ID; the response therefore includes both `contract_id` (the
  originally approved contract) and `verified_contract_id` (the persisted fresh
  contract). The original backend task did not change the frontend; the
  follow-up below records the frontend failure-handling changes.
- Fixes whose fresh findings cannot be tied to the original claim or the
  approved diff are treated as unverifiable and rolled back. This intentionally
  favors a safe false negative over claiming an unrelated pass.
- File, in-memory, and SQLite history state do not share one database
  transaction. Re-verification now compensates by deleting its pre-identified
  history row on failure; if that cleanup itself fails, the API reports the
  cleanup failure explicitly.

## Frontend API failure handling

### Problem

Approval, rejection, and re-verification API failures were caught by local
fallbacks in `frontend/src/context/ContractsContext.tsx`. Those fallbacks could
make the UI show an approved, rejected, or passed contract even though the
backend did not confirm the action.

### Changes made

1. **Made context actions asynchronous and authoritative**
   - `approveContract`, `rejectContract`, and `completeReverification` now
     return promises and propagate API errors to their caller.
   - Removed local approval/rejection/re-verification fallbacks. Contract,
     score, and history state are updated only after the relevant API request
     succeeds.
   - Re-verification replaces the original contract with the returned fresh
     contract, including when its content-derived ID changes.

2. **Made approval and rejection wait for the backend**
   - `frontend/src/pages/ApproveReject.tsx` awaits each action before showing a
     success toast or navigating.
   - The action buttons are disabled while a request is pending.
   - API failures show an error toast and keep the user on the review screen;
     no local contract state is changed.

3. **Made the re-verification screen reflect API outcome**
   - `frontend/src/pages/Reverified.tsx` displays the success result only after
     the re-verification request resolves.
   - On failure, it shows the error, emits an error toast, and offers retry and
     return-to-contract actions. It does not create local success state or a
     local history entry.
   - If the fresh contract has a new ID, the page follows that ID.

### Validation

```powershell
cd frontend
npm run test:logic
# 9 passed

npm run typecheck
# passed

npm run build
# passed
```

The initial type-check/build attempt found that frontend dependencies were not
installed. `npm ci` restored the lockfile dependencies. It reported five
dependency audit findings (two moderate, three high); they were not changed as
part of this UI behavior task. There is no React component-test harness in the
frontend package, so the async UI behavior is type-checked and build-validated,
but not covered by a component-level test.

## Re-verification history rollback and status score

### Changes made

1. **Compensate for history rows written before a later failure**
   - `history_db.new_history_run_id()` creates the run ID before persistence,
     and `save_history_run()` accepts that ID.
   - Added `delete_history_run()` so the re-verification error path can remove
     its own row even if the save function committed and then raised.
   - On persistence failure, the endpoint restores in-memory contracts/fixes,
     rolls back the file, and removes the identified history row. If history
     cleanup fails, it returns an explicit server error instead of hiding the
     incomplete rollback.

2. **Publish the post-fix score only after successful persistence**
   - Added a lock-protected score update in `app/api/verify.py`.
   - Successful disk-backed re-verification now updates
     `GET /verify/status` with the fresh score. Initial runs and failed
     re-verifications do not publish one.

### Tests and validation

- `backend/tests/test_history.py` verifies a specific history run can be
  removed.
- `backend/tests/test_api.py` verifies successful re-verification updates the
  status score, and simulates a history save that commits before raising to
  confirm the row, file change, and in-memory state are rolled back.
- Focused API/history tests: **65 passed**.
- Full backend suite: **606 passed**.

## Local directory and selected documentation verification

### Problem

Project Setup was labeled for GitHub URLs even though the backend could only
scan local directories. Non-directory values received a misleading queued
response, and the documentation selection was accepted by the API but ignored
by the scanners. The selected files therefore did not constrain which
documentation claims were verified, and re-verification had no saved scope to
reuse.

### Changes made

1. **Clarified Project Setup**
   - Replaced the GitHub URL prompt with a local directory path field and
     explained that the path must be accessible to the backend.
   - Replaced the fixed checkbox list with editable repository-relative
     documentation paths, one per line.
   - Clarified that the branch value is informational and does not change the
     checked-out branch.
   - Updated the verification progress and error screens to describe local
     scanning rather than cloning.
   - Demo defaults now match the files actually present in `sample_repo`.

2. **Validated local paths**
   - `POST /verify` returns a client error for empty/non-directory paths,
     including GitHub URLs, instead of reporting a queued job that will never
     run.
   - Added a shared resolver that validates selected files exist, have a
     supported documentation extension, are repository-relative, stay inside
     the repository after resolving symlinks, and are unique.
   - The API returns the validation detail to the frontend and retains rejected
     start errors in verification status. Failed starts, including after a
     refresh, do not restore stale contract/fix results.

3. **Applied selection to the verification pipeline**
   - Runtime, command, environment-documentation, and API-documentation scans
     now read only the validated selected documentation files.
   - Code, configuration, `.env.example`, and API implementation scans remain
     available as repository evidence sources.
   - Existing direct pipeline/agent calls without an explicit selection keep
     their previous documentation-discovery behavior.

4. **Persisted the selected scope**
   - Verification context now stores normalized repository-relative
     documentation paths.
   - Disk-backed re-verification passes the stored paths to the pipeline so it
     checks the same documentation sources as the original run.

5. **Updated project guidance and errors**
   - Replaced the outdated frontend-only README guidance with local backend and
     frontend startup instructions, path scope, and branch behavior.
   - API errors now preserve FastAPI `detail` messages, and the setup flow
     submits the current selection directly to avoid using stale React state.

### Tests added or updated

- `backend/tests/test_documentation_sources.py` covers normalized/deduplicated
  paths, invalid/missing/unsupported paths, traversal prevention, and the
  default-discovery compatibility path.
- `backend/tests/test_api.py` covers GitHub URL rejection, invalid local and
  documentation paths, selected-file scope, persistence, and re-verification
  reuse of the stored documentation selection.
- Existing sample-repository API tests now select both documentation files
  required for the full four-area result.

### Validation

- Full backend suite: **616 passed**.
- Frontend logic tests: **9 passed**.
- Frontend TypeScript typecheck: **passed**.
- Frontend production build: **passed**.
- Pylance signature-compatibility requests timed out; the Python call paths were
  exercised by the full backend suite.

## Explicit verification coverage and truthful UI language

### Problem

The dashboard presented generated contracts as if they represented the whole
documentation: `N claims checked`, `Evidence-backed results`, and
`Documentation Verified` when every generated contract passed. Categories with
zero contracts were rendered as `0%` or could read as unchecked, and the UI had
no way to say which documentation files or supported check categories were
actually included.

The rule-based scanners only generate results for four categories (runtime
versions, commands, configuration/environment references, and API routes). They
do not read or verify every statement, example, or code block, so the product
must not imply a complete documentation review.

### Changes made

1. **Added narrow coverage metadata to the backend**
   - `backend/app/core/models.py` adds `CoverageOutcome`, `DocumentationScope`,
     `CoverageCategory`, and `VerificationCoverage`.
   - `backend/app/verification/coverage.py` is a new pure builder that reports
     the selected documentation paths, the four supported areas in stable
     order, generated-result counts per area, and an explicit outcome.
   - Zero generated results produce `no_checkable_results`; they are never
     classified as `all_generated_checks_passed`.
   - `PipelineResult.coverage` is populated by every initial pipeline run. The
     field is optional on the model for backward compatibility with callers
     that construct results directly.

2. **Carried coverage through the API and re-verification**
   - `backend/app/api/verify.py` stores coverage with the verification state and
     returns it from both the synchronous `/verify` test path and
     `GET /verify/status`, so a page refresh can restore it.
   - `backend/app/api/reverify.py` recomputes coverage from the fresh scan,
     falls back to building it from the stored documentation scope when a
     caller supplies a legacy result without coverage, publishes it through
     `/verify/status`, and includes it in the re-verification response.

3. **Added frontend types, fallback derivation, and context state**
   - `frontend/src/types.ts` mirrors the new backend fields and adds
     `VerifyStatus` / `ReverificationResponse`.
   - `frontend/src/api/client.ts` types `/verify/status` and `/reverify/{id}`
     responses with coverage.
   - `frontend/src/utils/verification.ts` adds `deriveCoverage`, a fallback for
     older responses that derives the same categories and explicitly returns
     `no_checkable_results` for empty areas.
   - `frontend/src/context/ContractsContext.tsx` restores coverage on mount and
     after verification, updates it after re-verification, clears it on errors,
     and exposes it to pages.

4. **Replaced broad UI claims with coverage-aware language**
   - `frontend/src/components/CoverageSummary.tsx` (new) shows the selected
     documentation files, the four supported categories, per-category generated
     counts, and neutral empty states. It is reused on the Dashboard and Trust
     Score pages.
   - `frontend/src/pages/Dashboard.tsx` now says `generated checks` rather than
     `claims checked`, describes the score as covering only generated checks,
     and distinguishes `No checkable results` from `No issues in generated
     checks`.
   - `frontend/src/pages/TrustScore.tsx`, `TrustScoreGauge.tsx`, `Contracts.tsx`,
     `History.tsx`, `Issues.tsx`, `VerificationRunning.tsx`,
     `ProjectSetup.tsx`, `Reverified.tsx`, `ProgressIndicator.tsx`,
     `SpotlightSearch.tsx`, and `TopBar.tsx` were updated to avoid whole-document
     or whole-repository claims. The progress indicator no longer fabricates a
     `17 of 17 claims verified` count.
   - `frontend/src/styles/globals.css` adds compact coverage-scope, empty-card,
     and neutral success-state styles.

5. **Documented the meaning of coverage**
   - `README.md` adds a `What coverage means` section that lists the four
     supported categories, explains generated-result counts and trust-score
     basis, and states that zero-result categories are not passes.

### Files changed

- `backend/app/core/models.py`: adds coverage outcome/scope literals and the
  `CoverageCategory` / `VerificationCoverage` models.
- `backend/app/verification/coverage.py` (new): stable four-area coverage
  builder with honest empty-category outcomes.
- `backend/app/orchestration/pipeline.py`: records selected documentation,
  scope, and coverage on every initial pipeline result.
- `backend/app/api/verify.py`: stores coverage with verification state, returns
  it from `/verify` and `/verify/status`, and keeps it fresh after a successful
  re-verification.
- `backend/app/api/reverify.py`: rebuilds coverage when needed, publishes it,
  and includes it in the re-verification response.
- `backend/tests/test_coverage.py` (new): unit coverage for the builder.
- `backend/tests/test_pipeline.py`: coverage assertions for populated and empty
  repositories and for selected documentation.
- `backend/tests/test_api.py`: API assertions for selected scope, status
  restoration, empty results, and re-verification coverage.
- `frontend/src/types.ts`: TypeScript mirrors for coverage and status /
  re-verification responses.
- `frontend/src/api/client.ts`: typed coverage in status and re-verification
  responses.
- `frontend/src/utils/verification.ts`: `deriveCoverage` fallback and shared
  stable area ordering.
- `frontend/src/utils/verification.test.ts`: coverage derivation tests.
- `frontend/src/context/ContractsContext.tsx`: coverage state, mount/status
  restoration, re-verification updates, and reset behavior.
- `frontend/src/components/CoverageSummary.tsx` (new): selected files,
  supported categories, generated counts, and neutral empty states.
- `frontend/src/pages/Dashboard.tsx`: coverage-aware score heading, generated
  result counts, coverage panel, and honest empty/success states.
- `frontend/src/pages/TrustScore.tsx`: score described as a summary of generated
  checks plus the shared coverage panel.
- `frontend/src/components/TrustScoreGauge.tsx`: labels that avoid implying
  whole-document verification and support an explicit empty state.
- `frontend/src/pages/Contracts.tsx`: generated-check wording, selected-file
  context, and distinct "no checkable results" / filtered-empty states.
- `frontend/src/pages/History.tsx`: historical counts described as generated
  checks.
- `frontend/src/pages/Issues.tsx`: neutral empty-state language that does not
  imply the whole documentation was verified.
- `frontend/src/pages/VerificationRunning.tsx`: progress stages describe the
  four supported checks instead of repository-wide claim verification.
- `frontend/src/pages/ProjectSetup.tsx`: explains that only selected files are
  checked for the four supported categories.
- `frontend/src/pages/Reverified.tsx`: limits success language to the checked
  claim.
- `frontend/src/components/ProgressIndicator.tsx`: removes the fabricated
  `17 of 17 claims verified` count.
- `frontend/src/components/SpotlightSearch.tsx`: searches generated checks.
- `frontend/src/components/TopBar.tsx`: `Last check run` instead of
  `Last verified`.
- `frontend/src/styles/globals.css`: coverage scope, empty-card, and neutral
  success-state styles.
- `README.md`: documents what coverage means and what it does not cover.
- `technical_findings.md`: this completion report.

### Coverage field meanings

- `coverage.documentation`: repository-relative paths supplied by the user and
  included in the run in selection order. Empty when the caller used the
  scanners' default discovery.
- `coverage.documentation_scope`: `selected` when explicit paths were supplied,
  `repository_default` when scanners discovered documentation themselves.
- `coverage.categories`: exactly the four supported areas in stable order. Each
  entry contains `generated_results`, `passed`, `failed`, `warnings`, and
  `outcome`.
- `coverage.categories[].generated_results`: the number of contracts produced by
  rule-based scanners for that area. It is **not** the number of claims in the
  document.
- `coverage.categories[].outcome`: `all_generated_checks_passed` when at least
  one check was generated and none failed or warned, `issues_found` when a
  generated check failed or warned, and `no_checkable_results` when no checks
  were generated.
- `coverage.generated_results`: total generated contracts; equals
  `summary.total` for a run.

### Tests added or updated

- `backend/tests/test_coverage.py` (new) covers selected documentation,
  per-area counts, warning/failure outcomes, empty categories, all-passing
  categories, and repository-default scope.
- `backend/tests/test_pipeline.py` verifies coverage exists, lists all four
  supported areas, matches summary and per-area contract counts, reports the
  selected scope, and reports `no_checkable_results` for an empty repository.
- `backend/tests/test_api.py` verifies `/verify` and `/verify/status` report
  selected coverage, an empty project produces no checkable results, and a
  successful re-verification returns fresh coverage.
- `frontend/src/utils/verification.test.ts` adds coverage derivation tests,
  including the all-empty case.

### Validation

- Focused backend tests (`test_coverage.py`, `test_pipeline.py`,
  `test_api.py`): **139 passed**.
- Full backend suite: **631 passed**.
- Frontend logic tests: **11 passed**.
- Frontend TypeScript typecheck: **passed**.
- Frontend production build: **passed**.

### Remaining gaps and assumptions

- DocProof still cannot count "unchecked claims". Ordinary prose, examples, and
  code blocks are not reliably identifiable by the current rule-based scanners,
  so the UI does not report such a count.
- Coverage describes the four existing categories only. The rule parsers were
  not broadened as part of this task.
- Selected documentation files limit documentation claim sources, but code,
  configuration, `.env.example`, and backend route files remain evidence
  sources by design.
- History rows persist the score and summary but not coverage metadata; the
  history screen therefore describes generated checks without the selected-file
  scope.
- Coverage uses the backend's in-process verification state. If the backend
  restarts, status returns `idle` and coverage is absent until another run; the
  frontend then derives a fallback from whatever contracts it fetches.
- The trust score for a run with zero generated contracts remains `0.0` for
  formula consistency, but the UI labels it `No checkable results` rather than
  a low-confidence or passing result.

## Roadmap A1 — run-scoped verification record model

### Task

Add the `RunRecord` Pydantic model required by roadmap task A1. The record is
the durable identity for a verification run: repository path plus a redacted
display label, optional Git revision, documentation scope, lifecycle
status/error, summary/trust score/coverage, and timestamps.

### Changes made

- `backend/app/core/models.py`
  - Adds the `RunStatus` literal (`pending`, `running`, `completed`, `failed`).
  - Adds `RunRecord` with:
    - `run_id`
    - internal `repository_path` and display-only `repository_label`
    - optional `commit_revision`
    - `documentation` + `documentation_scope`
    - `status` + optional `error`
    - optional `summary`, `trust_score`, and `coverage`
    - `created_at` + optional `finished_at`
  - Adds `to_public_dict()`, the explicit public serialization boundary. It
    drops `repository_path`, re-derives `repository_label` from the internal
    path, replaces detailed errors with a generic public message, and validates
    top-level and coverage documentation paths as repository-relative.
    `model_dump()` remains the internal (storage) representation.
  - Validates that failed runs carry an error, non-failed runs do not carry an
    error, and `finished_at` is not earlier than `created_at`.
  - Rejects records that carry both `summary` and `coverage` when
    `summary.total` and `coverage.generated_results` disagree.
  - Normalizes `repository_label` on construction, so a caller-supplied full
    path cannot be stored as the label.
- `backend/app/core/labels.py` (new)
  - `display_label_for_repository` returns only the project folder name. It
    recognizes both `/` and `\\` separators on any host, discards drive
    prefixes, and falls back to `project` for root paths.
- `backend/app/core/run_record.py` (new)
  - Re-exports `display_label_for_repository` from `app.core.labels`.
  - `read_commit_revision` runs a read-only
    `git -C <repo> rev-parse --verify HEAD` with an argument array and bounded
    timeout. Missing Git, a non-repository directory, a non-zero exit, or a
    timeout all return `None`.
  - `create_run_record` builds the model, resolves the internal path, redacts
    the display label, captures the revision when available, and defaults
    `created_at` to the current UTC time.
- `backend/tests/test_run_record.py` (new)
  - Covers complete-run serialization with matching summary/coverage totals, an
    empty completed run with `no_checkable_results` coverage, a failed run with
    no results, and rejection of mismatched summary/coverage totals.
  - Proves `to_public_dict()` omits `repository_path` and redacts a bad
    full-path label for both POSIX and Windows-style paths, while
    `model_dump()` keeps the path for internal storage.
  - Covers error-state and timestamp validation, display-label redaction for
    both separator styles, root-path fallbacks, non-Git directories, a missing
    Git executable, and mocked Git success, non-zero exit, and timeout paths.

### Review fixes (targeted A1 follow-up)

1. **Safe public serialization.** `RunRecord` keeps the internal
   `repository_path` for storage, but public output now goes through
   `to_public_dict()`, which removes the path and derives the label from the
   internal path. Construction also normalizes `repository_label`, so a
   caller-supplied absolute path cannot survive in the field or in public
   output. Tests cover POSIX and Windows-style private paths with deliberately
   bad labels.
2. **Summary/coverage consistency.** A record with both `summary` and
   `coverage` is rejected when `summary.total` differs from
   `coverage.generated_results`. The complete-run test now builds three
   contracts so its summary and coverage agree. Valid empty runs and failed
   runs with absent results still pass.
3. **Git revision coverage.** Added mocked tests for a successful
   `rev-parse` (returns `HEAD`), a non-zero exit, and a timeout, while keeping
   the missing-Git and non-repository cases.
4. **Protect every public path-bearing field.** Public errors now use a generic
   message rather than forwarding arbitrary exception text. Documentation paths
   are normalized to `/` separators and reject absolute paths, drive paths, and
   parent traversal. The public serializer revalidates both documentation
   lists, protecting output even if a model is mutated after construction.

### Behavior and scope

The model and helper are additive. They are **not** yet wired into SQLite,
the API, or the frontend; those belong to A2 onward. Existing verification and
re-verification behavior is unchanged.

The model deliberately represents an empty completed run as
`summary.total == 0`, `trust_score == 0.0`, and coverage categories with
`no_checkable_results`. A failed run can omit summary, score, and coverage but
must include an error message and must not violate timestamp ordering. When
both summary and coverage are present, their totals must agree.

`model_dump()` remains internal and includes `repository_path`. Any future
user-facing surface (API response, history row, log line, CLI output) must call
`to_public_dict()` instead. That public view omits the repository path, derives
the label, withholds detailed error text, and emits only validated
repository-relative documentation paths. `repository_label` is always derived
from the internal path; caller-supplied labels are normalized rather than
trusted. Detailed errors remain available only in the internal model.

### Validation

- Focused run-record tests: **27 passed** (`python -m pytest
  tests/test_run_record.py -q`).
- Full backend suite: **658 passed** (`python -m pytest -q`).

### Gaps left for later roadmap tasks

- The revision is the local `HEAD` only; dirty-state detection, branch names,
  and remote identity are not included.
- `repository_label` is a derived basename, so two checkouts with the same
  folder name can share a display label, and a custom label cannot be supplied.
  The full path remains available internally for operational disambiguation.
- The public boundary is a model method only. A2/A3/A4 must ensure every
  user-facing response and history serialization uses `to_public_dict()`; a
  careless `model_dump()` would expose `repository_path` and detailed error
  text, which are intentionally retained only for internal use.
- Run records are not persisted yet (A2), not exposed through a run-scoped API
  (A3/A4), and not restored after restart (A6).
- Existing history rows are unchanged; no migration is part of A1.

## Roadmap A2 — versioned run-scoped SQLite storage

### Task

Add SQLite tables for `runs`, `contracts`, and `fixes` linked by `run_id` in
`backend/app/storage/history_db.py`, store the A1 `RunRecord` fields needed to
restore a completed run, record fix approval/rejection state, and introduce
schema versioning plus a migration from the previous history schema.

### Changes made

- `backend/app/storage/history_db.py`
  - Added `SCHEMA_VERSION = 2` and `PRAGMA user_version` migration handling.
    Version 0 is upgraded through the run-scoped schema; version 1 gets a
    corrective migration for compatibility rows whose documentation scope was
    not recorded. A database whose version is newer than the code supports
    fails explicitly instead of being modified.
  - Added the run-scoped `runs` table with `run_id` primary key plus internal
    repository path, redacted label, revision, documentation scope, status,
    error, summary, trust score, coverage, and created/finished timestamps.
    Two compatibility columns (`branch`, `run_type`) keep the existing history
    view working during the transition.
  - Added `contracts` and `fixes` tables with composite `(run_id, contract_id)`
    primary keys, foreign keys to `runs`, cascade deletes, and per-run indexes.
    Contracts store result and approval fields; fixes store the suggestion plus
    `approval_status` and `decided_at` human-decision fields.
  - The 0 → 1 migration creates the new tables and copies existing
    `history_runs` rows into `runs`. Legacy scope, coverage, and documentation
    were never recorded, so the migrated records use
    `documentation_scope: "unknown"`, empty documentation, and absent coverage.
    The original `history_runs` table and rows are retained.
  - Added `save_run_record()` / `get_run_record()` for complete run records.
    Re-saving a run updates its lifecycle/result fields without deleting child
    rows.
  - Added `save_contracts()` / `get_contracts()` / `get_contract()` and
    `set_contract_approval()`.
  - Added `save_fixes()` / `get_fixes()` / `get_fix()`, plus
    `set_fix_approval()` / `get_fix_approval()`. Re-saving fixes for a run
    preserves existing decisions for contract IDs that still have a fix.
  - Child writes raise `ValueError` for an unknown `run_id`.
  - The existing `save_history_run()`, `get_history()`, `get_latest_branch()`,
    `delete_history_run()`, and `clear_history()` entry points now read and
    write the `runs` table. The legacy response fields remain unchanged, but
    `repository` in both save results and history rows now contains the
    redacted folder label rather than the absolute path; the legacy "current"
    flag marks the newest completed run.
  - `get_history()` returns only completed runs with stored score and summary.
    Its repository filter still matches the internal absolute path.
  - Malformed JSON in persisted records raises an explicit `ValueError`
    instead of silently appearing as default/empty data.
  - Connections now use a transaction context manager that commits, rolls back
    on error, and closes. Foreign keys are enabled per connection.
- `backend/tests/test_history_storage.py` (new)
  - Verifies a fresh database is created directly at the current version with
    the three run-scoped tables and no legacy table.
  - Verifies run-record and contract round trips, per-run isolation for
    contracts and fixes, contract/fix approval decisions, preservation of
    decisions when fixes are regenerated, unknown-run rejection, and cascade
    deletion.
  - Verifies a version-0 fixture database upgrades: `user_version` advances,
    legacy `history_runs` rows remain, history is readable in newest-first
    order with the old summary/score/branch/revision fields, and migrated rows
    load as `RunRecord` values with unknown scope, empty documentation, and
    absent coverage.
  - Verifies the version-1→2 migration marks legacy compatibility rows with no
    saved documentation as unknown without changing records that do have a
    selected documentation list.
  - Verifies a migrated database accepts new run-scoped rows.
  - Covers redacted history labels, exclusion of failed runs even when they
    contain partial results, and explicit errors for malformed JSON in run
    records and public history.
- `backend/tests/fixtures/history_schema_v0.db` (new)
  - Version-0 SQLite database containing two historical `history_runs` rows,
    used by the upgrade test.

### Behavior and scope

The storage layer is now run-scoped, but the API and frontend are not wired to
it yet. Current verification and re-verification still keep live contracts,
fixes, and coverage in process memory, and the compatibility history path still
writes summary/score rows. Consequently, restart-safe restoration of a completed
run through the API remains A4/A6 work.

Existing history rows are preserved by the migration. Old rows cannot gain scope
or coverage that was never recorded; their scope is explicitly marked
`unknown` until new run records provide it. The legacy history response exposes
only the redacted repository label, while repository filtering continues to
use the stored internal path. Failed, pending, or running records are excluded
from the compatibility history list.

### Validation

- Focused storage tests: **20 passed** (`python -m pytest
  tests/test_history_storage.py -q`).
- History plus storage tests: **24 passed**
  (`python -m pytest tests/test_history.py tests/test_history_storage.py -q`).
- Full backend suite: **678 passed** (`python -m pytest -q`).

### Gaps left for later roadmap tasks

- No API route exposes run-scoped access to `runs`, `contracts`, or `fixes`
  yet; the compatibility `/history` route reads summary rows from `runs` only.
  Run-scoped endpoints are A4 onward.
- The legacy history list excludes failed, pending, and running runs; the
  run-scoped history/list behavior will be defined with A3/A4/A7.
- Migrated legacy rows keep their original `history_runs` copy; the old table is
  intentionally not dropped, but it is no longer the source for `get_history`.
- Legacy rows have unknown documentation scope and no coverage, and the
  migration does not attempt to reconstruct them.
- Contract IDs are unique within a run; the database does not enforce global
  uniqueness, which matches the run-scoped identity model.

## A4a — Run-scoped API and per-run live storage

### Execution model finding

Before A4a, `POST /verify` started the pipeline in a daemon background thread
and returned `202`, except under pytest where the handler detected
`"pytest" in sys.modules`, joined the thread, and returned a completed `200`.
A4a keeps the non-blocking background execution model (no worker pool, queue,
or cancellation) and records it in ADR 0001. The pytest-specific join was
replaced by an injectable executor in `backend/app/runs/execution.py`.
Production uses `ThreadExecutor`; tests install `SynchronousExecutor`.

`POST /runs` persists a `RunRecord` with status `running` before submitting the
pipeline, then returns `202` with `Location: /runs/{run_id}`. `GET
/runs/{run_id}` is authoritative for progress and result. A pipeline failure is
recorded on the run with status `failed`; public output exposes only the safe
redacted error message from `RunRecord.to_public_dict()`.

### Storage and API changes

- Added `backend/app/api/runs.py` with:
  - `POST /runs`
  - `GET /runs` (`status` and `limit` filters, default completed)
  - `GET /runs/{run_id}`
  - `GET /runs/{run_id}/contracts`
  - `GET /runs/{run_id}/contracts/{contract_id}`
  - `GET /runs/{run_id}/fixes`
  - `GET /runs/{run_id}/trust-score`
- Added `backend/app/runs/service.py` for validation, run creation, execution,
  contract/fix ID collision handling, and successor-run persistence.
  - Exact duplicate contracts/fixes are deduplicated.
  - Non-identical ID collisions fail the run explicitly instead of overwriting.
  - Validation errors return `422` before any run row is written.
- Added `backend/app/api/legacy.py` and rewired the global routes to resolve
  the latest run once through `backend/app/storage/run_state.py`, then read or
  write the same `history_db` rows:
  - `GET /contracts`, `GET /contracts/{id}`, `GET /fixes`, `GET /trust-score`
    return `404` when no run exists.
  - `POST /approve/{id}` and `POST /reject/{id}` update only the latest run's
    contract approval state.
  - `POST /reverify/{id}` reads contract/fix/context from the resolved run,
    applies and verifies the fix as before, then persists a successor run and
    makes it the latest run. Origin run results remain unchanged.
  - `GET /verify/status` reports the latest run status; before any run it keeps
    the existing `idle`/validation-error behavior required by the current
    frontend polling flow. This is the documented exception to the legacy
    "no run returns 404" adapter rule.
- `backend/app/storage/history_db.py` gained `get_run_type()` and
  `list_run_records()` for run listing and distinguishing re-verification
  successors. No schema version change was made in A4a.
- `backend/app/storage/repository.py` is now a compatibility facade over the
  latest run in `history_db` rather than an in-memory store.
- `backend/app/storage/db.py` is now an immutable seed fixture module used by
  legacy unit tests; `backend/app/main.py` no longer seeds a live store.
- `backend/app/storage/run_state.py` holds the process-local latest-run pointer
  and verification context. Results are not stored there.

### Tests

- Added `backend/tests/test_run_scoped_api.py` covering:
  - running state persisted before execution, `202` + `Location`, and async
    completion via a manual executor;
  - canonical read routes;
  - isolation between two runs on different projects;
  - independent `(run_id, contract_id)` state across two runs;
  - `404` unknown run/contract and `422` validation with no run created;
  - failed-run durable identity and safe public error;
  - public run/listing views omitting absolute paths;
  - exact-duplicate deduplication and conflicting-ID run failure;
  - legacy no-run `404`s, frontend-facing legacy flow, and re-verification
    successor becoming latest.
- Updated `backend/tests/conftest.py` to inject the synchronous executor and
  reset process-local state per test.
- Updated `backend/tests/test_api.py` to create a stored seed run per test and
  to simulate re-verification persistence failure through
  `history_db.save_contracts`.

### Validation

- Focused A4a tests: **13 passed**
  (`python -m pytest tests/test_run_scoped_api.py -q`).
- API/history/storage/fix-agent subset: **175 passed**
  (`python -m pytest tests/test_api.py tests/test_history.py tests/test_history_storage.py tests/test_fix_agent.py -q`).
- Full backend suite: **691 passed** (`python -m pytest -q`).

### Gaps left for later tasks

- A4b adds canonical approve/reject/reverify routes, the fix lifecycle state
  machine, stale-target hashes, crash-safe apply/recovery, lineage migration,
  and `409` handling.
- A4c adds verified `Link`/`Deprecation` headers and the final compatibility
  removal plan.
- A6 restores the latest-run pointer/results across restart and marks zombie
  running runs as failed with `interrupted`.
- A7 migrates the frontend to `run_id` and removes the legacy adapters.

## A4b — Canonical fix lifecycle and crash-safe re-verification

### Lifecycle and API

- Added canonical run-scoped decision routes in `backend/app/api/runs.py`:
  - `POST /runs/{run_id}/contracts/{contract_id}/approve`
  - `POST /runs/{run_id}/contracts/{contract_id}/reject`
  - `POST /runs/{run_id}/contracts/{contract_id}/reverify`
  These routes resolve the exact run, contract, and fix and never fall back to
  the latest run.
- Added `backend/app/fixes/lifecycle.py` with the transition table:
  `proposed -> approved | rejected`, `approved -> applying`,
  `applying -> confirmed | rolled_back`. Terminal states are `rejected`,
  `confirmed`, and `rolled_back`. Invalid transitions return `409` with
  `detail.code = "invalid_transition"` on canonical routes.
- Contract `approvalStatus` remains separate from fix `lifecycleState`.
  `FixState`/`get_fix_state()` expose the separate stored metadata. Legacy
  approve/reject adapters use the same decision logic but still permit seeded
  contracts without a stored fix to record a decision.
- Canonical approve/reject return `FixLifecycleResponse`; public lifecycle and
  successor responses never contain absolute repository paths.
- `POST /runs/{run_id}/contracts/{contract_id}/reverify` returns `202` with
  `successor_run_id`, `origin_run_id`, `target_contract_id`, and
  `Location: /runs/{successor_run_id}`. The transitional
  `POST /reverify/{contract_id}` runs the same implementation synchronously and
  keeps the historical completed response shape until the adapter is removed
  at the end of A7.

### Target hashes, apply safety, and recovery

- Fix generation records the SHA-256 hash of the target file's raw bytes
  (`target_file_hash`) through `attach_target_hashes()`.
- Approval validates the target (`target_missing` / `stale_target`, both `409`)
  and captures a baseline hash for migrated legacy fixes that lack one.
- Re-verification requires `approved`, captures a pre-edit snapshot, records
  `applying` with `backup_content`, persists a successor run with status
  `running` and lineage (`origin_run_id`, `target_contract_id`), and only then
  submits the apply/scan task. A persistence failure while creating the
  successor marks the fix `rolled_back` without touching the file.
- `write_fix_snapshot()` re-reads the file and checks its hash against both the
  snapshot and the expected hash immediately before writing. File writes and
  restores use raw bytes so platform newline translation cannot corrupt content
  or invalidate hashes.
- Execution order is: write fix, fresh scan with the stored documentation
  scope, match the verified passing contract, compare trust score, persist
  successor contracts/fixes/run and mark the origin fix `confirmed`. Any scan,
  matching, or persistence failure restores the snapshot, clears the backup,
  records the origin fix as `rolled_back`, and records the successor run as
  `failed` with `reverification_outcome = "rolled_back"` and a safe reason.
- If restoration of the file snapshot fails, DocProof does not falsely report a
  successful rollback. The successor is failed with
  `reverification_outcome = "rollback_failed"`, the origin fix stays
  `applying`, the backup remains retained, and the reason is
  `rollback_failed` or `interrupted_restore_failed`. Startup recovery retries
  restoration without clearing the backup and does not mark it rolled_back
  unless restoration succeeds.
- Unexpected execution exceptions are caught by `_execute_safely()` and still
  record a safe rollback.
- `recover_interrupted_fixes()` runs during FastAPI lifespan startup. For each
  `applying` fix it completes confirmation when a completed successor is
  already `confirmed`; otherwise it restores the backup when available and marks
  both the fix and any running successor `rolled_back` with reason
  `interrupted`.

### Schema version 3

- `history_db.SCHEMA_VERSION` is now `3`.
- `runs` gains `origin_run_id`, `target_contract_id`,
  `reverification_outcome`, and `reverification_reason`.
- `fixes` gains `lifecycle_state` (default `proposed`), `lifecycle_reason`,
  `target_file_hash`, and `backup_content`.
- `_migrate_v2_to_v3()` uses additive column migration and preserves all
  existing runs/contracts/fixes. Existing `approved`/`rejected` decisions are
  copied into `lifecycle_state`; no lineage or hash is invented for old rows.
- `save_fixes()` preserves existing decisions, lifecycle state, backup, and
  hash through conflict updates that only refresh suggestion content fields and
  `COALESCE` the target hash.
- Added `backend/tests/fixtures/history_schema_v2.db` as the A4a-era fixture.
- After re-verification confirmation, fresh successor fixes are stored with new
  hashes and `proposed` state; the successor becomes the latest legacy run
  pointer without modifying origin results.

### Tests

- Extended `backend/tests/test_run_scoped_api.py` with focused A4b coverage:
  - canonical reject and approve paths and invalid follow-up transitions;
  - exact-run scoping with no mutation of another run;
  - stale and missing target handling at approval and before re-verification;
  - pre-apply hash recheck using a deferred executor;
  - successful confirmation with lineage, `Location`, pollable successor
    outcome, immutable origin results, and no absolute paths;
  - verification failure and post-edit persistence failure restoring the file
    and recording rollback;
  - startup recovery for interrupted `applying` fixes, including a confirmed
    successor.
- Extended `backend/tests/test_history_storage.py` with a v2-to-v3 migration
  test asserting preserved history and approvals.
- Updated the legacy frontend flow test to expect `409` for `approve` followed
  by `reject` on the same fix, while verifying the approval is unchanged.
- Updated `backend/tests/test_api.py` monkeypatch targets from
  `app.api.reverify.run_orchestration_pipeline` to
  `app.runs.reverification.run_orchestration_pipeline` after moving the shared
  implementation out of the legacy adapter.

### Validation

- Focused A4b/run-scoped storage tests: **48 passed**
  (`python -m pytest tests/test_run_scoped_api.py tests/test_history_storage.py -q`).
  This was re-verified against an archived copy of A4b `HEAD` at the start of
  A4c; the A4b-time record of 46 passed was stale.
- Full backend suite: **706 passed** (`python -m pytest -q`), also re-verified
  against an archived copy of A4b `HEAD` at the start of A4c. The A4b-time
  record of 704 passed was stale.

### Gaps left for later tasks

- A4c adds deprecation headers (`Link`/`Deprecation`) and the final legacy
  compatibility removal plan.
- Legacy reverify remains synchronous through A7; the canonical route is
  asynchronous.
- A6 still must restore the latest-run pointer/results across restart beyond
  the A4b `applying` recovery and handle zombie running runs.
- A7 migrates the frontend to `run_id` and removes the legacy adapters.

## A4c — Legacy adapter deprecation headers and removal plan

### Verified HTTP standards

- **RFC 9745, "The Deprecation HTTP Response Header Field" (March 2025)**,
  §2.1 and §2.2: `Deprecation` is an Item Structured Header Field whose value
  MUST be a Date as defined by RFC 9651 §3.3.7 (`@` followed by Unix seconds).
  The date may be past or future and announces when the resource was or will
  be deprecated. Sending it does not change resource behavior (§5). A4c uses
  `Deprecation: @1797897600`, which is `2026-12-22T00:00:00Z`, the date the
  A4c deprecation took effect. The RFC example timestamp `@1688169599` was
  not copied as the project date.
- **RFC 5829, "Link Relation Types for Simple Version Navigation between Web
  Resources" (Informational, April 2010)**, §3.6: defines the registered
  `successor-version` link relation for pointing to a successor version in a
  version history. A4c uses `Link: <canonical-path>;
  rel="successor-version"` (RFC 8288 Link syntax) to point to the canonical
  run-scoped replacement route. RFC 5829 is Informational and originally
  targets versioned resources; the canonical route is treated as the
  successor resource for the deprecated adapter.
- **RFC 9111 §5.5**: obsoletes the `Warning` header field (the IANA Warn Code
  Registry also notes it has been obsoleted for HTTP per RFC 9111). No
  `Warning` header is emitted.

ADR 0001's Headers section was corrected to say "obsoletes" rather than
"deprecates" for `Warning`, to record the RFC 9745 Structured Field Date
requirement precisely, and to document the chosen deprecation date and no-run
link behavior.

### Implementation

- Added shared header helpers in `backend/app/api/legacy.py`:
  `legacy_header_values()`, `apply_legacy_headers()`, and
  `legacy_http_exception()`, plus the fixed deprecation date and
  `successor-version` relation constants.
- All ten transitional adapters now emit `Deprecation` and `Link`, including
  handler errors and framework validation errors:

  A small middleware fallback in `backend/app/main.py` adds `Deprecation` and
  a `/runs` collection `Link` to legacy responses that did not already set
  them, such as `422` request-validation responses. Route handlers still set
  the accurate run-scoped `Link` whenever a run or contract ID is resolved.
  - `POST /verify` -> created run `/runs/{run_id}` (preserves `202` +
    `Location: /runs/{run_id}` in asynchronous operation and the completed
    legacy response shape).
  - `GET /verify/status` -> latest run `/runs/{run_id}`, or `/runs` when no
    run/record exists.
  - `GET /contracts` -> `/runs/{run_id}/contracts`.
  - `GET /contracts/{id}` -> `/runs/{run_id}/contracts/{id}`.
  - `GET /fixes` -> `/runs/{run_id}/fixes`.
  - `GET /trust-score` -> `/runs/{run_id}/trust-score`.
  - `POST /approve/{id}` -> `/runs/{run_id}/contracts/{id}/approve`.
  - `POST /reject/{id}` -> `/runs/{run_id}/contracts/{id}/reject`.
  - `POST /reverify/{id}` -> origin run's canonical
    `/runs/{run_id}/contracts/{id}/reverify`; the successor run still becomes
    the latest run for subsequent adapter calls, and the legacy synchronous
    response shape is unchanged.
  - `GET /history` -> `/runs`.
- When no run exists, data-route `404` responses and idle `/verify/status`
  link to the `/runs` collection; no run ID is invented. Stale process-local
  pointers to deleted runs still return explicit `404`.
- Unexpected exceptions from legacy handlers are logged and converted to a
  generic `500 Internal Server Error` response carrying both headers; exception
  details are not exposed in the response. Non-legacy exceptions continue to
  propagate to the normal server error handling.
- No legacy adapter was removed. The removal plan remains: delete these ten
  adapters at the end of A7 once the frontend uses `run_id` throughout;
  `GET /health` and all canonical `/runs/...` routes remain.
- Canonical routes do not emit the legacy deprecation headers.

### Tests

- Extended `backend/tests/test_run_scoped_api.py` with A4c compatibility
  coverage:
  - Structured Field Date syntax and value for `Deprecation`, exact `Link`
    successor relation syntax, and absence of `Warning`.
  - Full route matrix through every transitional route in the historical
    legacy flow, including response bodies/status codes, `202` + `Location`,
    and every `Link` target.
  - Legacy re-verification historical response shape and successor becoming
    the latest run for status, contracts, contract detail, fixes, and score,
    with an origin-only contract returning `404` instead of leaking across
    runs.
  - No-run and stale-pointer explicit `404`s, legacy request-validation `422`
    headers, plus `/verify/status` idle and `/history` collection links.
  - Unexpected legacy handler failures return a logged, safe `500` with both
    headers and no exception details in the response.
  - Cross-run delegation checks with two runs on different repositories.
  - Canonical routes check that no legacy `Deprecation`/`Link`/`Warning`
    headers are emitted.

### Validation

- Focused A4c/run-scoped tests: **36 passed** in 27.49s
  (`python -m pytest tests/test_run_scoped_api.py -q`).
- Legacy API/history subset: **70 passed** in 35.58s
  (`python -m pytest tests/test_api.py tests/test_history.py -q`).
- Full backend suite: **715 passed** in 68.21s (`python -m pytest -q`).
- Archived A4b `HEAD` verification: focused **48 passed**
  (`python -m pytest tests/test_run_scoped_api.py tests/test_history_storage.py -q`)
  and full **706 passed** (`python -m pytest -q`).
- `git diff --check`: passed with no whitespace errors (Git printed only
  working-copy LF/CRLF conversion warnings).

### Gaps left for later tasks

- A5 adds the lifecycle integration test with two interleaved runs on
  different projects.
- A6 restores the latest-run pointer/results across restart and handles
  zombie running runs.
- A7 migrates the frontend to `run_id`, persists history scope display, and
  removes the deprecated legacy adapters at the end of A7.
