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
