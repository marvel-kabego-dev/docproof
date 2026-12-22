# ADR 0001 — Run-scoped API shape

- **Status:** Accepted with amendments (2026-12-14)
- **Roadmap task:** A3
- **Decision owner:** project owner
- **Amended by:** A3 acceptance message of 2026-12-14

## Context

DocProof already has a run identity in its data model (`RunRecord` and the
run-scoped `runs`, `contracts`, and `fixes` SQLite tables), but the live API is
global:

- `GET /contracts`, `GET /fixes`, and `GET /trust-score` read one in-process
  store keyed only by contract ID;
- `POST /verify` writes one global verification context;
- `GET /verify/status` reports only the most recent run;
- the frontend calls every endpoint without a run identifier.

The SQLite schema enforces `(run_id, contract_id)`, but the live path can still
mix results from different runs. A3 chooses the API shape before A4 implements
it.

### Current execution model (recorded before A4a)

`POST /verify` currently starts the pipeline in a background `threading.Thread`
in normal operation and returns `202` immediately, so the frontend can poll
`GET /verify/status`. When the process is running under pytest, the handler
joins that thread and returns a completed `200` response for synchronous tests.
A4a keeps the background execution model; it does not introduce a worker pool,
queue, cancellation, or blocking execution. A4a replaces the pytest-specific
join with an injectable test executor and persists the run as `running` before
executing it.

## Decision 1 — Route shape

**Use resource-style nested routes. `run_id` is part of the path, never an
optional query or body parameter.**

| Method | Canonical route | Purpose |
|---|---|---|
| `GET` | `/health` | Unchanged, global |
| `POST` | `/runs` | Start a run; body is `ProjectSelection`; persist `running`, execute, return `202` with `Location: /runs/{run_id}` |
| `GET` | `/runs` | History list, newest first; default completed runs, optional status/limit filters |
| `GET` | `/runs/{run_id}` | Authoritative run status and detail |
| `GET` | `/runs/{run_id}/contracts` | Contracts belonging to that run |
| `GET` | `/runs/{run_id}/contracts/{contract_id}` | One contract, resolved only inside that run |
| `GET` | `/runs/{run_id}/fixes` | Fixes belonging to that run |
| `GET` | `/runs/{run_id}/trust-score` | Score for that run |
| `POST` | `/runs/{run_id}/contracts/{contract_id}/approve` | Record human approval (A4b) |
| `POST` | `/runs/{run_id}/contracts/{contract_id}/reject` | Record human rejection (A4b) |
| `POST` | `/runs/{run_id}/contracts/{contract_id}/reverify` | Apply an approved fix and create a successor run (A4b) |

Error semantics:

- Unknown run → `404` naming the run.
- Contract or fix absent from an existing run → `404` saying it is not part of
  that run. The server never falls back to another run.
- Malformed request input → `422`, synchronously, before any run is created.
- Pipeline failures happen after run creation and are recorded on that run with
  a safe public error.

## Decision 2 — Contract ID uniqueness

**Contract IDs are unique only within a run. The logical key is
`(run_id, contract_id)`.**

- Keep the existing deterministic, human-readable IDs (`RT-…`, `CMD-…`,
  `CFG-…`, `API-…`).
- The same contract ID may legitimately appear in two runs of the same project.
- No route resolves a contract without a `run_id`.
- Per-run storage, not a global dictionary, is the live source of truth.
- A4a deduplicates exact duplicates and fails the run explicitly on
  non-identical collisions. It never overwrites one contract with another.
- A collision on realistic input is a defect in the ID scheme (for example, a
  missing source location), not normal behavior. It must be fixed in the
  generators, not handled by silent replacement.

## Decision 3 — Legacy global routes

The global routes are transitional adapters. They are not a second store and
they do not define a second identity.

- A4a keeps every existing global route working for the current frontend:
  `POST /verify`, `GET /verify/status`, `GET /contracts`,
  `GET /contracts/{id}`, `GET /fixes`, `GET /trust-score`,
  `POST /approve/{id}`, `POST /reject/{id}`, `POST /reverify/{id}`, and
  `GET /history`.
- Each adapter resolves the latest run **once**, then reads or writes through
  the same per-run store. If no run exists in this process, it returns an
  explicit `404`; it never returns seed or stale contracts.
- “Latest” means the most recently created run in this process.
- Re-verification creates a run, so the successor becomes the latest run. This
  changes which run the adapters resolve after a successful re-verification and
  must be tested.
- A4a does not add deprecation headers. A4c adds the headers after verifying
  current HTTP standards.
- The compatibility layer is removed at the end of A7, once the frontend uses
  `run_id` throughout. `GET /health` remains global.

## Decision 4 — Frontend carries `run_id`

**The URL is the source of truth; context mirrors it; `sessionStorage` is only a
resume hint.**

```text
/                              Project setup
/runs/:runId/verify            Running status
/runs/:runId/dashboard         Dashboard
/runs/:runId/contracts         Contracts
/runs/:runId/contracts/:id     Contract detail
/runs/:runId/contracts/:id/fix Approve/reject
/runs/:runId/contracts/:id/reverified
/runs/:runId/issues
/runs/:runId/trust-score
/history                       Cross-run history list
```

- `POST /runs` returns `run_id`; the client navigates to
  `/runs/{run_id}/verify`.
- Every run-scoped API client function requires `runId`; there is no “latest
  run” default in the client.
- On refresh, `useParams()` supplies the run ID. A `404` shows an explicit
  unavailable-run state and links to setup/history.
- Two browser tabs may hold two different runs without collision.
- `sessionStorage` may remember the last active run for a resume link, but the
  setup form prefill remains its only authoritative use.

## Amendments to the accepted proposal

### Lifecycle state versus verification results

Verification results of a run — contracts, summary, trust score, and coverage —
are **immutable**. Re-verification never rewrites the original run's results.

Fix lifecycle state is mutable. A human decision changes only the targeted
fix's lifecycle. The state machine is:

```text
proposed -> approved | rejected
approved -> applying
applying -> confirmed | rolled_back
```

Any other transition returns `409 Conflict`. A4b implements this state machine.
The existing `approval_status` remains the human decision; the lifecycle state
is stored separately so the two concepts are not conflated.

### Lineage

A successor re-verification run records:

- `origin_run_id` — nullable; the run whose approved fix was applied;
- `target_contract_id` — nullable; the contract whose fix was applied.

The response link alone is insufficient: it is lost on refresh, and a real file
change needs an audit trail. This requires a versioned SQLite migration plus an
upgrade test from a previous-schema fixture. The migration is **A4b**, schema
version 3. It also adds the successor run's re-verification outcome and the
fix content hash described below.

### Re-verification is asynchronous

`POST /runs/{run_id}/contracts/{contract_id}/reverify` returns:

- `202 Accepted`;
- `Location: /runs/{successor_run_id}`;
- a body containing the successor run ID and the origin run/contract IDs.

The successor run is persisted before work begins. Its final state records
`confirmed`, `rolled_back`, or `rollback_failed`; the origin fix remains
`rolled_back` for a successful rollback, or remains `applying` with its backup
preserved when file restoration itself fails. The origin fix lifecycle state does not
claim successful rollback when restoration failed.
outcome. `GET /runs/{successor_run_id}` is authoritative for progress and
result.

On failure:

1. restore the file from the backup;
2. still persist the successor run (status `failed`, outcome `rolled_back`);
3. set the origin fix lifecycle state to `rolled_back`;
4. leave the origin run's verification results unchanged.

A synchronous request would hold an HTTP connection for a full scan and would
lose the outcome on refresh. Asynchronous status is consistent with the
existing initial-verification model.

### Staleness protection

Each fix stores a SHA-256 hash of the **entire target file's raw bytes** at
suggestion-generation time, relative to the repository root. The scope is the
whole file, not only the patched lines, because line-local hashes miss changes
elsewhere that make the patch unsafe.

The hash is checked:

1. when the human approves the fix;
2. again immediately before applying it.

On mismatch, refuse with `409` and code `stale_target`, and ask for a new scan.
A missing target file returns `409` with code `target_missing`. Both errors are
specific, not generic failures.

### Crash-safe apply order

A file write and a database write cannot share one transaction, so the system
does not promise atomicity. The order is:

1. back up the original file;
2. record `applying` in the database;
3. write the fix;
4. re-scan;
5. record `confirmed`, or restore from the backup, record `rolled_back`, and
   record a safe public reason.

At process startup, any fix left in `applying` is recovered: restore from the
backup when present, mark it `rolled_back`, and record a safe public reason.

### Public output

The public run view never exposes the absolute repository path. It exposes the
redacted display label only. This applies to run detail, run lists, history, and
any run API filter. `RunRecord.to_public_dict()` is the serialization boundary.

### Headers

Current standards were checked against the published RFCs:

- RFC 9745 (March 2025) §2.1 defines `Deprecation` as an Item Structured
  Header Field whose value MUST be a Date as per RFC 9651 §3.3.7, for example
  `Deprecation: @1688169599`. The date identifies when the resource is or will
  be deprecated; sending it does not change resource behavior (§2.2, §5).
- RFC 9111 §5.5 obsoletes the `Warning` header field, and the IANA Warn Code
  Registry notes that it has been obsoleted for HTTP, so this project does not
  send it.
- RFC 5829 §3.6 (Informational) defines the registered `successor-version` link
  relation for pointing at a successor version in a version history. A4c uses
  it for the run-scoped replacement route in an RFC 8288 `Link` header.

A4c sends `Deprecation: @1797897600` (2026-12-22T00:00:00Z, when the
deprecation took effect) and `Link: <canonical-path>;
rel="successor-version"` on legacy adapters. It does not send `Warning`.
When an adapter has no run, its link points to the `/runs` collection rather
than inventing a run ID. `Location` on `202` is part of A4a (run creation) and
A4b (re-verification).

### Zombie runs

At process startup, runs still marked `running` are marked `failed` with the
safe public reason `interrupted`. Implementation may land in A6, but the rule is
fixed now.

## Alternatives and trade-offs

### Route shape

| Option | Trade-off |
|---|---|
| **Nested `/runs/{run_id}/...` (chosen)** | Structural isolation and explicit errors; longer paths and more router code. |
| `run_id` query/body on existing routes | Smaller diff, but easy to omit; contract ambiguity remains. |
| Flat action routes with `{run_id, contract_id}` body | Explicit but less cacheable and weaker to validate. |
| Run-prefixed contract IDs | Avoids routes but leaks run identity into IDs and still needs run context. |

### Contract ID uniqueness

| Option | Trade-off |
|---|---|
| **Stable IDs scoped by `(run_id, contract_id)` (chosen)** | Preserves readable IDs and cross-run comparison; requires per-run storage. |
| Globally unique UUID/run-prefixed IDs | No collisions but loses stability and readability. |
| Keep global deterministic IDs | Cheapest, but silently overwrites results and violates run isolation. |

### Legacy routes

| Option | Trade-off |
|---|---|
| **Deprecate, delegate to latest, remove after A7 (chosen)** | Keeps the current frontend working through A4–A6; temporary dual semantics. |
| Remove immediately in A4 | Strongest isolation, but breaks the frontend until A7. |
| Keep forever | Preserves the global latest-run identity and stale-result risk. |

### Frontend run state

| Option | Trade-off |
|---|---|
| **URL param + context + required API argument (chosen)** | Survives refresh, supports tabs and shareable links; larger A7 routing change. |
| Context/sessionStorage only | Smaller change but fragile on refresh and across tabs. |
| Server-side latest run | Reintroduces the ambiguity this ADR removes. |

## Consequences

- A4a adds the canonical read routes and per-run storage, keeps legacy adapters,
  and keeps the existing background execution model.
- A4b adds canonical lifecycle routes, the fix state machine, hash checks,
  crash-safe apply/recovery, lineage migration, and `409` handling.
- A4c adds verified deprecation headers, compatibility tests, and the removal
  plan for the end of A7.
- A5 requires A4b; A6 requires A4a; A7 requires A4b.
- Existing API tests move to run-scoped paths and no longer depend on a seeded
  live store.
- The `GET /history` repository filter must not require an absolute path in the
  run-scoped surface; display labels alone are not unique, so A4a/A7 decide
  whether to keep a label filter or omit it.
