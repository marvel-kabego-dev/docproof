# DocProof


> Your code has tests. Your documentation should too.

DocProof verifies whether documentation claims still match repository evidence. The React frontend sends a local project directory and selected documentation paths to the FastAPI backend. GitHub URLs are not cloned or scanned.

For the product goal, current architecture, supported checks, limitations, and
planned scope, see the [DocProof project handout](handout_information.md).
Coding agents should follow [AGENT.md](AGENT.md) and execute tasks in
[scope_redefinition.md](scope_redefinition.md) order.

## Stack

- React 18
- TypeScript
- Vite
- React Router
- Plain CSS with design tokens
- FastAPI verification backend

## Run the backend

```bash
cd backend
python -m venv .venv
```

Activate the virtual environment (`.\.venv\Scripts\Activate.ps1` on Windows or `source .venv/bin/activate` on macOS/Linux), then run:

```bash
pip install -r requirements.txt
python -m uvicorn app.main:app --reload
```

The API is available at `http://localhost:8000`.

## Run the frontend

```bash
cd frontend
npm install
npm run dev
```

Vite normally opens at `http://localhost:5173`.

Set `VITE_API_BASE_URL=http://localhost:8000` in `frontend/.env` if the frontend and backend are served from different origins.

## Local verification scope

- The directory path must be accessible to the machine running the backend.
- Documentation paths are relative to that directory, one path per line. Only those selected files are scanned for documentation claims.
- Repository code, package/configuration files, and backend routes remain evidence sources and are scanned independently.
- The branch field is informational; DocProof does not change the local checkout.
- Re-verification reuses the same selected documentation paths.

## What coverage means

DocProof does **not** read or verify every statement in the selected
documentation files. It runs deterministic, rule-based checks for four
supported categories:

1. Runtime versions
2. Project commands
3. Environment and configuration references
4. API routes

Each result in the API (`coverage.categories`) reports how many checks were
**generated** for that category, along with passed/failed/warning counts. The
Documentation Trust Score is calculated only from those generated checks.

A category with zero generated results is reported as
`no_checkable_results`. It is never treated as a pass, and the UI must not show
it as 100% verified. Ordinary prose, examples, code blocks, and claims outside
the four categories are not counted as "unchecked claims" because the current
rule-based scanners cannot reliably identify them.

Coverage metadata also records the selected repository-relative documentation
paths and whether they were explicitly selected (`selected`) or discovered by
the scanners (`repository_default`).

## Checks

```bash
cd frontend
npm run typecheck
npm run test:logic
npm run build
```

## Demo workflow

1. Open `/`.
2. Click **Try Demo Project**.
3. Click **Run Verification**.
4. Watch DocProof verify the bundled sample project.
5. Review the Dashboard and Trust Score.
6. Open a failed Documentation Contract such as `DP-001`.
7. Inspect repository evidence.
8. Click **Review Fix**.
9. Click **Approve & Re-verify**.
10. Watch the contract change from failed to passed and the Trust Score increase.

## Routes

- `/` Project Setup
- `/verify` Verification Running
- `/dashboard` Overview Dashboard
- `/contracts` Documentation Contracts
- `/contracts/:id` Contract Detail
- `/contracts/:id/fix` Human Approval / Diff
- `/contracts/:id/reverified` Re-verification Result
- `/issues` Issues & Fixes
- `/trust-score` Documentation Trust Score
- `/history` Verification History

The demo button targets the bundled `sample_repo`. For another project, enter a local directory path and its repository-relative documentation files in Project Setup.
