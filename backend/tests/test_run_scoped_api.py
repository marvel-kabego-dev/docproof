"""Tests for the run-scoped API and storage layer (roadmap A4a)."""
from __future__ import annotations

import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from app.core.models import (
    _PUBLIC_RUN_ERROR,
    DocumentationContract,
    FixSuggestion,
    VerificationSummary,
)
from app.core.run_record import create_run_record
from app.main import app
from app.orchestration.pipeline import PipelineResult
from app.runs import execution, reverification
from app.storage import history_db

client = TestClient(app)

SAMPLE_REPO = Path(__file__).resolve().parents[2] / "sample_repo"
SAMPLE_BACKEND = Path(__file__).resolve().parents[2] / "backend"


def _payload(repository: Path | str, documentation: list[str] | None = None) -> dict:
    return {
        "repository": str(repository),
        "branch": "main",
        "documentation": documentation or ["README.md"],
    }


def _start_run(
    repository: Path | str = SAMPLE_REPO,
    documentation: list[str] | None = None,
) -> str:
    response = client.post(
        "/runs",
        json=_payload(repository, documentation),
    )
    assert response.status_code == 202
    body = response.json()
    run_id = body["run_id"]
    assert response.headers["location"] == f"/runs/{run_id}"
    return run_id


def _contract(
    contract_id: str,
    *,
    claim: str = "Requires Node.js 18+",
    status: str = "fail",
) -> DocumentationContract:
    return DocumentationContract(
        id=contract_id,
        area="runtime_requirements",
        source="README.md#L1",
        claim=claim,
        expected="Node.js >=18",
        actual="Node.js >=20",
        status=status,
        evidence="package.json requires Node.js >=20.",
        suggested_fix="Requires Node.js 20+",
        approvalStatus="pending",
        approved=False,
        reverified=False,
    )


def _pipeline_result(
    contracts: list[DocumentationContract],
) -> PipelineResult:
    return PipelineResult(
        contracts=contracts,
        fixes=[],
        reverification=None,
        summary=VerificationSummary(
            total=len(contracts),
            passed=sum(1 for c in contracts if c.status == "pass"),
            failed=sum(1 for c in contracts if c.status == "fail"),
            warnings=sum(1 for c in contracts if c.status == "warning"),
        ),
        trust_score=0.0,
        trust_score_after=None,
        elapsed_seconds=0.0,
    )


def _copy_sample_repository(destination: Path) -> Path:
    repo = destination / "sample_repo"
    shutil.copytree(SAMPLE_REPO, repo)
    shutil.copytree(SAMPLE_BACKEND / "app", destination / "backend" / "app")
    return repo


def _iter_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _iter_strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _iter_strings(item)


# ---------------------------------------------------------------------------
# Creation, execution model, and canonical reads
# ---------------------------------------------------------------------------


def test_run_is_persisted_running_before_execution_and_returns_202():
    class ManualExecutor:
        synchronous = False

        def __init__(self):
            self.tasks = []

        def submit(self, task):
            self.tasks.append(task)

            class Handle:
                synchronous = False

                def wait(self):
                    return None

            return Handle()

    manual = ManualExecutor()
    execution.set_executor(manual)

    run_id = _start_run()

    running = client.get(f"/runs/{run_id}")
    assert running.status_code == 200
    assert running.json()["status"] == "running"
    assert running.json()["summary"] is None
    assert len(manual.tasks) == 1

    # Running runs are visible with an explicit status filter.
    assert any(
        run["run_id"] == run_id
        for run in client.get("/runs?status=running").json()
    )

    manual.tasks[0]()

    completed = client.get(f"/runs/{run_id}").json()
    assert completed["status"] == "completed"
    assert completed["summary"]["total"] == completed["coverage"]["generated_results"]
    assert completed["trust_score"] is not None


def test_canonical_routes_return_run_scoped_data():
    run_id = _start_run(SAMPLE_REPO, ["README.md", "docs/api.md"])

    detail = client.get(f"/runs/{run_id}")
    assert detail.status_code == 200
    assert detail.json()["run_id"] == run_id
    assert detail.json()["status"] == "completed"

    contracts = client.get(f"/runs/{run_id}/contracts")
    assert contracts.status_code == 200
    contract_list = contracts.json()
    assert len(contract_list) > 0

    first_id = contract_list[0]["id"]
    one = client.get(f"/runs/{run_id}/contracts/{first_id}")
    assert one.status_code == 200
    assert one.json()["id"] == first_id

    fixes = client.get(f"/runs/{run_id}/fixes")
    assert fixes.status_code == 200
    assert isinstance(fixes.json(), list)

    score = client.get(f"/runs/{run_id}/trust-score")
    assert score.status_code == 200
    assert score.json()["score"] == detail.json()["trust_score"]

    listed = client.get("/runs")
    assert listed.status_code == 200
    assert [run["run_id"] for run in listed.json()] == [run_id]


# ---------------------------------------------------------------------------
# Isolation and per-run identity
# ---------------------------------------------------------------------------


def test_two_runs_on_different_projects_are_isolated(tmp_path):
    repo_a = SAMPLE_REPO
    repo_b = _copy_sample_repository(tmp_path)
    readme_b = repo_b / "README.md"
    readme_b.write_text(
        readme_b.read_text(encoding="utf-8").replace(
            "Node.js 18+",
            "Node.js 16+",
        ),
        encoding="utf-8",
    )

    run_a = _start_run(repo_a)
    run_b = _start_run(repo_b)

    contracts_a = client.get(f"/runs/{run_a}/contracts").json()
    contracts_b = client.get(f"/runs/{run_b}/contracts").json()

    claims_a = {c["claim"] for c in contracts_a}
    claims_b = {c["claim"] for c in contracts_b}

    assert any("Node.js 18+" in claim for claim in claims_a)
    assert not any("Node.js 16+" in claim for claim in claims_a)
    assert any("Node.js 16+" in claim for claim in claims_b)

    # Reading run B never changed run A's stored result.
    assert client.get(f"/runs/{run_a}/contracts").json() == contracts_a

    ids_a = {c["id"] for c in contracts_a}
    ids_b = {c["id"] for c in contracts_b}
    only_in_b = ids_b - ids_a
    assert only_in_b

    missing = client.get(f"/runs/{run_a}/contracts/{sorted(only_in_b)[0]}")
    assert missing.status_code == 404
    assert "not part of run" in missing.json()["detail"]


def test_same_contract_id_in_two_runs_is_independent():
    run_one = _start_run()
    run_two = _start_run()

    contracts_one = client.get(f"/runs/{run_one}/contracts").json()
    contracts_two = client.get(f"/runs/{run_two}/contracts").json()
    assert {c["id"] for c in contracts_one} == {c["id"] for c in contracts_two}

    target = next(
        contract
        for contract in contracts_two
        if contract["approvalStatus"] == "pending"
    )
    contract_id = target["id"]

    approved = client.post(f"/approve/{contract_id}")
    assert approved.status_code == 200
    assert approved.json()["approvalStatus"] == "approved"

    latest = client.get(f"/runs/{run_two}/contracts/{contract_id}").json()
    older = client.get(f"/runs/{run_one}/contracts/{contract_id}").json()

    assert latest["approvalStatus"] == "approved"
    assert older["approvalStatus"] == "pending"


# ---------------------------------------------------------------------------
# Error semantics
# ---------------------------------------------------------------------------


def test_unknown_run_and_unknown_contract_return_404():
    for path in (
        "/runs/run-missing",
        "/runs/run-missing/contracts",
        "/runs/run-missing/contracts/RT-1",
        "/runs/run-missing/fixes",
        "/runs/run-missing/trust-score",
    ):
        response = client.get(path)
        assert response.status_code == 404
        assert "run-missing" in response.json()["detail"]

    run_id = _start_run()
    response = client.get(f"/runs/{run_id}/contracts/DOES-NOT-EXIST")
    assert response.status_code == 404
    assert "not part of run" in response.json()["detail"]


def test_validation_error_returns_422_without_creating_a_run(tmp_path):
    bad_inputs = [
        {
            "repository": str(tmp_path / "missing"),
            "branch": "main",
            "documentation": ["README.md"],
        },
        {
            "repository": "https://github.com/example/repo",
            "branch": "main",
            "documentation": ["README.md"],
        },
        {
            "repository": str(SAMPLE_REPO),
            "branch": "main",
            "documentation": ["../README.md"],
        },
        {},
    ]

    for payload in bad_inputs:
        response = client.post("/runs", json=payload)
        assert response.status_code == 422

    for status in ("running", "completed", "failed"):
        assert client.get(f"/runs?status={status}").json() == []


def test_pipeline_failure_is_recorded_on_run_with_safe_public_error(
    monkeypatch,
):
    def explode(**_):
        raise RuntimeError(f"boom at {SAMPLE_REPO}")

    monkeypatch.setattr(
        "app.runs.service.run_orchestration_pipeline",
        explode,
    )

    run_id = _start_run()

    detail = client.get(f"/runs/{run_id}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["status"] == "failed"
    assert body["error"] == _PUBLIC_RUN_ERROR
    assert body["run_id"] == run_id
    assert body["repository_label"] == "sample_repo"
    assert "repository_path" not in body
    for text in _iter_strings(body):
        assert str(SAMPLE_REPO) not in text

    assert client.get(f"/runs/{run_id}/contracts").json() == []
    assert client.get(f"/runs/{run_id}/fixes").json() == []

    failed = client.get("/runs?status=failed").json()
    assert [run["run_id"] for run in failed] == [run_id]
    assert client.get("/runs").json() == []


def test_public_run_views_omit_absolute_repository_path(tmp_path):
    repo = _copy_sample_repository(tmp_path)
    run_id = _start_run(repo)

    detail = client.get(f"/runs/{run_id}").json()
    listed = client.get("/runs").json()

    assert detail["repository_label"] == "sample_repo"
    assert "repository_path" not in detail
    assert listed[0]["repository_label"] == "sample_repo"
    assert "repository_path" not in listed[0]

    for body in (detail, listed):
        for text in _iter_strings(body):
            assert str(tmp_path) not in text


# ---------------------------------------------------------------------------
# ID uniqueness
# ---------------------------------------------------------------------------


def test_exact_duplicate_contracts_are_deduplicated(monkeypatch):
    duplicate = _contract("RT-DUP")
    monkeypatch.setattr(
        "app.runs.service.run_orchestration_pipeline",
        lambda **_: _pipeline_result([duplicate, duplicate]),
    )

    run_id = _start_run()

    detail = client.get(f"/runs/{run_id}").json()
    assert detail["status"] == "completed"
    assert detail["summary"]["total"] == 1

    contracts = client.get(f"/runs/{run_id}/contracts").json()
    assert [contract["id"] for contract in contracts] == ["RT-DUP"]


def test_conflicting_contract_ids_fail_run_explicitly(monkeypatch):
    first = _contract("RT-COLLISION", claim="Requires Node.js 18+")
    second = _contract("RT-COLLISION", claim="Requires Node.js 16+")
    monkeypatch.setattr(
        "app.runs.service.run_orchestration_pipeline",
        lambda **_: _pipeline_result([first, second]),
    )

    run_id = _start_run()

    detail = client.get(f"/runs/{run_id}").json()
    assert detail["status"] == "failed"
    assert detail["error"] == _PUBLIC_RUN_ERROR
    assert client.get(f"/runs/{run_id}/contracts").json() == []


# ---------------------------------------------------------------------------
# Legacy route delegation
# ---------------------------------------------------------------------------


def test_legacy_routes_return_404_when_no_run_exists():
    for method, path in (
        ("GET", "/contracts"),
        ("GET", "/contracts/DP-001"),
        ("GET", "/fixes"),
        ("GET", "/trust-score"),
        ("POST", "/approve/DP-001"),
        ("POST", "/reject/DP-001"),
        ("POST", "/reverify/DP-001"),
    ):
        response = client.request(method, path)
        assert response.status_code == 404
        assert "No verification run" in response.json()["detail"]

    assert client.get("/verify/status").json()["status"] == "idle"


def test_legacy_frontend_flow_uses_latest_run_only():
    first = client.post("/verify", json=_payload(SAMPLE_REPO))
    assert first.status_code == 200
    first_body = first.json()
    assert first_body["status"] == "completed"

    status = client.get("/verify/status").json()
    assert status["status"] == "complete"
    assert status["coverage"]["documentation"] == ["README.md"]

    contracts = client.get("/contracts").json()
    assert len(contracts) == len(first_body["contracts"])

    failing = next(
        contract for contract in contracts if contract["status"] == "fail"
    )
    contract_id = failing["id"]
    assert client.get(f"/contracts/{contract_id}").status_code == 200

    fixes = client.get("/fixes").json()
    assert any(fix["contract_id"] == contract_id for fix in fixes)

    assert client.get("/trust-score").json()["score"] == first_body["trust_score"]

    approved = client.post(f"/approve/{contract_id}")
    assert approved.status_code == 200
    assert approved.json()["approvalStatus"] == "approved"

    rejected = client.post(f"/reject/{contract_id}")
    # Approving then rejecting the same fix is not a valid lifecycle path.
    assert rejected.status_code == 409

    # Each legacy write touched only the latest run, and the rejected
    # transition did not overwrite the earlier approval.
    run_ids = [
        run["run_id"]
        for run in client.get("/runs").json()
    ]
    assert len(run_ids) == 1
    run_contract = client.get(
        f"/runs/{run_ids[0]}/contracts/{contract_id}"
    ).json()
    assert run_contract["approvalStatus"] == "approved"


def test_legacy_reverify_successor_becomes_latest_run(tmp_path):
    repo = _copy_sample_repository(tmp_path)

    verify_response = client.post("/verify", json=_payload(repo))
    assert verify_response.status_code == 200

    origin_run_id = client.get("/runs").json()[0]["run_id"]
    fixes = client.get("/fixes").json()
    assert fixes
    contract_id = fixes[0]["contract_id"]

    approved = client.post(f"/approve/{contract_id}")
    assert approved.status_code == 200
    origin_before = client.get(
        f"/runs/{origin_run_id}/contracts/{contract_id}"
    ).json()

    response = client.post(f"/reverify/{contract_id}")
    assert response.status_code == 200
    body = response.json()
    successor_id = body["run_id"]
    assert successor_id != origin_run_id

    # The successor is the latest run, so legacy reads resolve it.
    latest_contracts = client.get("/contracts").json()
    assert body["verified_contract_id"] in {
        contract["id"] for contract in latest_contracts
    }

    successor = client.get(f"/runs/{successor_id}").json()
    assert successor["status"] == "completed"
    assert successor["repository_label"] == "sample_repo"

    # The origin run's stored result was not rewritten.
    origin_after = client.get(
        f"/runs/{origin_run_id}/contracts/{contract_id}"
    ).json()
    assert origin_after == origin_before

# ---------------------------------------------------------------------------
# Roadmap A4b: canonical fix lifecycle, lineage, and crash-safe re-verification
# ---------------------------------------------------------------------------

_LIFECYCLE_CONTRACT_ID = "RT-LIFE"


def _lifecycle_repo(tmp_path: Path) -> tuple[Path, Path]:
    repo = tmp_path / "lifecycle_repo"
    repo.mkdir()
    readme = repo / "README.md"
    readme.write_text("Requires Node.js 18+\n", encoding="utf-8")
    return repo, readme


def _failing_fix_result() -> PipelineResult:
    contract = _contract(_LIFECYCLE_CONTRACT_ID, claim="Requires Node.js 18+")
    fix = FixSuggestion(
        contract_id=_LIFECYCLE_CONTRACT_ID,
        area="runtime_requirements",
        patch_type="doc_edit",
        target_file="README.md",
        description="Update the documented Node.js version.",
        diff=(
            "--- a/README.md\n"
            "+++ b/README.md\n"
            "@@ -1,1 +1,1 @@\n"
            "-Requires Node.js 18+\n"
            "+Requires Node.js 20+"
        ),
        raw_fix="Requires Node.js 20+",
    )
    return PipelineResult(
        contracts=[contract],
        fixes=[fix],
        reverification=None,
        summary=VerificationSummary(
            total=1,
            passed=0,
            failed=1,
            warnings=0,
        ),
        trust_score=0.0,
        trust_score_after=None,
        elapsed_seconds=0.0,
    )


def _passing_fresh_result() -> PipelineResult:
    contract = _contract(
        _LIFECYCLE_CONTRACT_ID,
        claim="Requires Node.js 20+",
        status="pass",
    )
    return PipelineResult(
        contracts=[contract],
        fixes=[],
        reverification=None,
        summary=VerificationSummary(
            total=1,
            passed=1,
            failed=0,
            warnings=0,
        ),
        trust_score=100.0,
        trust_score_after=None,
        elapsed_seconds=0.0,
    )


def _run_with_fix(
    tmp_path: Path,
    monkeypatch,
) -> tuple[str, Path]:
    repo, readme = _lifecycle_repo(tmp_path)
    result = _failing_fix_result()
    monkeypatch.setattr(
        "app.runs.service.run_orchestration_pipeline",
        lambda **_: result,
    )
    run_id = _start_run(repo)
    assert client.get(f"/runs/{run_id}").json()["status"] == "completed"
    return run_id, readme


def _approve(run_id: str, contract_id: str = _LIFECYCLE_CONTRACT_ID):
    return client.post(
        f"/runs/{run_id}/contracts/{contract_id}/approve"
    )


def _reverify(run_id: str, contract_id: str = _LIFECYCLE_CONTRACT_ID):
    return client.post(
        f"/runs/{run_id}/contracts/{contract_id}/reverify"
    )


def test_canonical_reject_path_and_invalid_follow_up(tmp_path, monkeypatch):
    run_id, _ = _run_with_fix(tmp_path, monkeypatch)

    fixes = client.get(f"/runs/{run_id}/fixes").json()
    assert fixes[0]["lifecycle_state"] == "proposed"

    rejected = client.post(
        f"/runs/{run_id}/contracts/{_LIFECYCLE_CONTRACT_ID}/reject"
    )
    assert rejected.status_code == 200
    body = rejected.json()
    assert body["run_id"] == run_id
    assert body["contract_id"] == _LIFECYCLE_CONTRACT_ID
    assert body["approval_status"] == "rejected"
    assert body["lifecycle_state"] == "rejected"
    assert "repository_path" not in body

    invalid = _approve(run_id)
    assert invalid.status_code == 409
    assert invalid.json()["detail"]["code"] == "invalid_transition"

    contract = client.get(
        f"/runs/{run_id}/contracts/{_LIFECYCLE_CONTRACT_ID}"
    ).json()
    assert contract["approvalStatus"] == "rejected"
    assert contract["approved"] is False
    assert client.get(f"/runs/{run_id}/fixes").json()[0][
        "lifecycle_state"
    ] == "rejected"


def test_canonical_approve_path_and_invalid_follow_up(tmp_path, monkeypatch):
    run_id, _ = _run_with_fix(tmp_path, monkeypatch)

    approved = _approve(run_id)
    assert approved.status_code == 200
    assert approved.json()["approval_status"] == "approved"
    assert approved.json()["lifecycle_state"] == "approved"

    invalid = client.post(
        f"/runs/{run_id}/contracts/{_LIFECYCLE_CONTRACT_ID}/reject"
    )
    assert invalid.status_code == 409
    assert invalid.json()["detail"]["code"] == "invalid_transition"
    assert _approve(run_id).status_code == 409

    contract = client.get(
        f"/runs/{run_id}/contracts/{_LIFECYCLE_CONTRACT_ID}"
    ).json()
    assert contract["approvalStatus"] == "approved"
    assert contract["approved"] is True


def test_canonical_reverify_requires_an_approved_fix(tmp_path, monkeypatch):
    run_id, _ = _run_with_fix(tmp_path, monkeypatch)

    response = _reverify(run_id)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "approval_required"
    assert len(client.get("/runs").json()) == 1


def test_canonical_wrong_run_and_contract_do_not_mutate(tmp_path, monkeypatch):
    repo, _ = _lifecycle_repo(tmp_path)
    result = _failing_fix_result()
    monkeypatch.setattr(
        "app.runs.service.run_orchestration_pipeline",
        lambda **_: result,
    )
    run_one = _start_run(repo)
    run_two = _start_run(repo)

    assert _approve(run_one).status_code == 200

    state_one = history_db.get_fix_state(run_one, _LIFECYCLE_CONTRACT_ID)
    state_two = history_db.get_fix_state(run_two, _LIFECYCLE_CONTRACT_ID)
    assert state_one is not None and state_one.lifecycle_state == "approved"
    assert state_two is not None and state_two.lifecycle_state == "proposed"

    missing_contract = client.post(
        f"/runs/{run_two}/contracts/NO-SUCH-CONTRACT/approve"
    )
    assert missing_contract.status_code == 404
    missing_run = client.post(
        f"/runs/run-missing/contracts/{_LIFECYCLE_CONTRACT_ID}/approve"
    )
    assert missing_run.status_code == 404

    contract_two = client.get(
        f"/runs/{run_two}/contracts/{_LIFECYCLE_CONTRACT_ID}"
    ).json()
    assert contract_two["approvalStatus"] == "pending"
    assert contract_two["approved"] is False
    assert history_db.get_fix_state(run_one, _LIFECYCLE_CONTRACT_ID).lifecycle_state == "approved"


def test_canonical_approve_detects_stale_and_missing_targets(
    tmp_path,
    monkeypatch,
):
    run_id, readme = _run_with_fix(tmp_path, monkeypatch)

    readme.write_text("Requires Node.js 18+\nChanged\n", encoding="utf-8")
    stale = _approve(run_id)
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "stale_target"
    assert client.get(
        f"/runs/{run_id}/contracts/{_LIFECYCLE_CONTRACT_ID}"
    ).json()["approvalStatus"] == "pending"
    assert client.get(f"/runs/{run_id}/fixes").json()[0][
        "lifecycle_state"
    ] == "proposed"

    readme.unlink()
    missing = _approve(run_id)
    assert missing.status_code == 409
    assert missing.json()["detail"]["code"] == "target_missing"


def test_canonical_reverify_confirms_lineage_and_keeps_origin_immutable(
    tmp_path,
    monkeypatch,
):
    run_id, readme = _run_with_fix(tmp_path, monkeypatch)
    assert _approve(run_id).status_code == 200

    origin_before = client.get(f"/runs/{run_id}").json()
    origin_contracts_before = client.get(f"/runs/{run_id}/contracts").json()
    fresh = _passing_fresh_result()
    monkeypatch.setattr(
        "app.runs.reverification.run_orchestration_pipeline",
        lambda **_: fresh,
    )

    response = _reverify(run_id)
    assert response.status_code == 202
    body = response.json()
    successor_id = body["successor_run_id"]
    assert body["origin_run_id"] == run_id
    assert body["target_contract_id"] == _LIFECYCLE_CONTRACT_ID
    assert response.headers["location"] == f"/runs/{successor_id}"
    assert "repository_path" not in body
    for text in _iter_strings(body):
        assert str(tmp_path) not in text

    successor_response = client.get(response.headers["location"])
    assert successor_response.status_code == 200
    successor = successor_response.json()
    assert successor["status"] == "completed"
    assert successor["origin_run_id"] == run_id
    assert successor["target_contract_id"] == _LIFECYCLE_CONTRACT_ID
    assert successor["reverification_outcome"] == "confirmed"
    assert successor["repository_label"] == "lifecycle_repo"
    assert "repository_path" not in successor
    for text in _iter_strings(successor):
        assert str(tmp_path) not in text

    # Origin verification results are never rewritten.
    assert client.get(f"/runs/{run_id}").json() == origin_before
    assert client.get(f"/runs/{run_id}/contracts").json() == origin_contracts_before

    origin_state = history_db.get_fix_state(run_id, _LIFECYCLE_CONTRACT_ID)
    assert origin_state is not None
    assert origin_state.lifecycle_state == "confirmed"
    assert origin_state.approval_status == "approved"

    successor_contracts = client.get(
        f"/runs/{successor_id}/contracts"
    ).json()
    verified = next(
        contract
        for contract in successor_contracts
        if contract["id"] == _LIFECYCLE_CONTRACT_ID
    )
    assert verified["status"] == "pass"
    assert verified["reverified"] is True
    assert verified["approved"] is True
    assert readme.read_text(encoding="utf-8") == "Requires Node.js 20+\n"


def test_canonical_reverify_rolls_back_when_fresh_verification_fails(
    tmp_path,
    monkeypatch,
):
    run_id, readme = _run_with_fix(tmp_path, monkeypatch)
    assert _approve(run_id).status_code == 200
    before = readme.read_bytes()

    def explode(**_):
        raise RuntimeError("fresh scan exploded")

    monkeypatch.setattr(
        "app.runs.reverification.run_orchestration_pipeline",
        explode,
    )

    response = _reverify(run_id)
    assert response.status_code == 202
    successor_id = response.json()["successor_run_id"]

    successor = client.get(f"/runs/{successor_id}").json()
    assert successor["status"] == "failed"
    assert successor["reverification_outcome"] == "rolled_back"
    assert successor["error"] == _PUBLIC_RUN_ERROR

    assert readme.read_bytes() == before
    state = history_db.get_fix_state(run_id, _LIFECYCLE_CONTRACT_ID)
    assert state is not None
    assert state.lifecycle_state == "rolled_back"
    assert state.approval_status == "approved"
    origin_contract = client.get(
        f"/runs/{run_id}/contracts/{_LIFECYCLE_CONTRACT_ID}"
    ).json()
    assert origin_contract["status"] == "fail"
    assert origin_contract["reverified"] is False


def test_canonical_reverify_reports_rollback_failure(
    tmp_path,
    monkeypatch,
):
    run_id, readme = _run_with_fix(tmp_path, monkeypatch)
    assert _approve(run_id).status_code == 200

    def explode(**_):
        raise RuntimeError("fresh scan exploded")

    monkeypatch.setattr(
        "app.runs.reverification.run_orchestration_pipeline",
        explode,
    )

    def fail_restore(_snapshot):
        raise OSError("disk is read-only")

    monkeypatch.setattr(
        "app.runs.reverification.restore_snapshot",
        fail_restore,
    )

    response = _reverify(run_id)
    assert response.status_code == 202
    successor_id = response.json()["successor_run_id"]

    successor = client.get(f"/runs/{successor_id}").json()
    assert successor["status"] == "failed"
    assert successor["reverification_outcome"] == "rollback_failed"
    assert successor["reverification_reason"] == "rollback_failed"

    state = history_db.get_fix_state(run_id, _LIFECYCLE_CONTRACT_ID)
    assert state is not None
    assert state.lifecycle_state == "applying"
    assert state.lifecycle_reason == "rollback_failed"
    assert history_db.get_fix_backup(
        run_id,
        _LIFECYCLE_CONTRACT_ID,
    ) is not None
    assert readme.read_text(encoding="utf-8") == "Requires Node.js 20+\n"


def test_canonical_reverify_restores_file_when_persistence_fails(
    tmp_path,
    monkeypatch,
):
    run_id, readme = _run_with_fix(tmp_path, monkeypatch)
    assert _approve(run_id).status_code == 200
    before = readme.read_bytes()

    fresh = _passing_fresh_result()
    monkeypatch.setattr(
        "app.runs.reverification.run_orchestration_pipeline",
        lambda **_: fresh,
    )

    def fail_save_contracts(*args, **kwargs):
        raise RuntimeError("database write failed")

    monkeypatch.setattr(history_db, "save_contracts", fail_save_contracts)

    response = _reverify(run_id)
    assert response.status_code == 202
    successor_id = response.json()["successor_run_id"]

    successor = client.get(f"/runs/{successor_id}").json()
    assert successor["status"] == "failed"
    assert successor["reverification_outcome"] == "rolled_back"
    assert successor["reverification_reason"] == "persistence_error"
    assert readme.read_bytes() == before

    state = history_db.get_fix_state(run_id, _LIFECYCLE_CONTRACT_ID)
    assert state is not None
    assert state.lifecycle_state == "rolled_back"
    assert history_db.get_fix_backup(
        run_id,
        _LIFECYCLE_CONTRACT_ID,
    ) is None


def test_canonical_reverify_rechecks_hash_immediately_before_apply(
    tmp_path,
    monkeypatch,
):
    run_id, readme = _run_with_fix(tmp_path, monkeypatch)
    assert _approve(run_id).status_code == 200

    class DeferredExecutor:
        synchronous = False

        def __init__(self):
            self.tasks = []

        def submit(self, task):
            self.tasks.append(task)

            class Handle:
                synchronous = False

                def wait(self):
                    return None

            return Handle()

    deferred = DeferredExecutor()
    execution.set_executor(deferred)
    fresh = _passing_fresh_result()
    monkeypatch.setattr(
        "app.runs.reverification.run_orchestration_pipeline",
        lambda **_: fresh,
    )

    response = _reverify(run_id)
    assert response.status_code == 202
    successor_id = response.json()["successor_run_id"]
    assert len(deferred.tasks) == 1

    # The request accepted the snapshot, then the file changed before apply.
    changed = b"Requires Node.js 18+\nExternal edit\n"
    readme.write_bytes(changed)
    deferred.tasks[0]()

    assert readme.read_bytes() == changed
    successor = client.get(f"/runs/{successor_id}").json()
    assert successor["status"] == "failed"
    assert successor["reverification_outcome"] == "rolled_back"
    assert successor["reverification_reason"] == "stale_target"
    state = history_db.get_fix_state(run_id, _LIFECYCLE_CONTRACT_ID)
    assert state is not None
    assert state.lifecycle_state == "rolled_back"


def test_canonical_reverify_detects_stale_and_missing_target_before_accepting(
    tmp_path,
    monkeypatch,
):
    run_id, readme = _run_with_fix(tmp_path, monkeypatch)
    assert _approve(run_id).status_code == 200

    changed = b"Requires Node.js 18+\nChanged\n"
    readme.write_bytes(changed)
    stale = _reverify(run_id)
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "stale_target"
    assert readme.read_bytes() == changed
    assert len(client.get("/runs").json()) == 1

    readme.unlink()
    missing = _reverify(run_id)
    assert missing.status_code == 409
    assert missing.json()["detail"]["code"] == "target_missing"
    assert history_db.get_fix_state(
        run_id,
        _LIFECYCLE_CONTRACT_ID,
    ).lifecycle_state == "approved"


def test_startup_recovery_rolls_back_interrupted_applying_fix(
    tmp_path,
    monkeypatch,
):
    run_id, readme = _run_with_fix(tmp_path, monkeypatch)
    assert _approve(run_id).status_code == 200
    original_bytes = readme.read_bytes()
    backup = original_bytes.decode("utf-8")

    applied = history_db.set_fix_lifecycle(
        run_id,
        _LIFECYCLE_CONTRACT_ID,
        "applying",
        expected_states=("approved",),
        backup_content=backup,
    )
    assert applied is True
    readme.write_bytes(b"Requires Node.js 20+\n")

    successor_id = history_db.new_history_run_id()
    successor = create_run_record(
        run_id=successor_id,
        repository_path=readme.parent,
        documentation=["README.md"],
        documentation_scope="selected",
        status="running",
        origin_run_id=run_id,
        target_contract_id=_LIFECYCLE_CONTRACT_ID,
    )
    history_db.save_run_record(
        successor,
        branch="main",
        run_type="reverify",
    )

    # Entering the app lifespan runs startup recovery.
    with TestClient(app):
        pass

    assert readme.read_bytes() == original_bytes
    state = history_db.get_fix_state(run_id, _LIFECYCLE_CONTRACT_ID)
    assert state is not None
    assert state.lifecycle_state == "rolled_back"
    assert state.lifecycle_reason == "interrupted"
    recovered = history_db.get_run_record(successor_id)
    assert recovered is not None
    assert recovered.status == "failed"
    assert recovered.reverification_outcome == "rolled_back"
    assert recovered.reverification_reason == "interrupted"


def test_startup_recovery_preserves_applying_when_restore_fails(
    tmp_path,
    monkeypatch,
):
    run_id, readme = _run_with_fix(tmp_path, monkeypatch)
    assert _approve(run_id).status_code == 200
    backup = readme.read_bytes().decode("utf-8")

    assert history_db.set_fix_lifecycle(
        run_id,
        _LIFECYCLE_CONTRACT_ID,
        "applying",
        expected_states=("approved",),
        backup_content=backup,
    )
    readme.write_bytes(b"Requires Node.js 20+\n")

    successor_id = history_db.new_history_run_id()
    successor = create_run_record(
        run_id=successor_id,
        repository_path=readme.parent,
        documentation=["README.md"],
        documentation_scope="selected",
        status="running",
        origin_run_id=run_id,
        target_contract_id=_LIFECYCLE_CONTRACT_ID,
    )
    history_db.save_run_record(
        successor,
        branch="main",
        run_type="reverify",
    )

    class RestoreFailure:
        def write_bytes(self, _content):
            raise OSError("disk is read-only")

    monkeypatch.setattr(
        "app.runs.reverification.resolve_target",
        lambda *_args, **_kwargs: RestoreFailure(),
    )

    recovered_count = reverification.recover_interrupted_fixes()

    assert recovered_count == 0
    assert readme.read_bytes() == b"Requires Node.js 20+\n"
    state = history_db.get_fix_state(
        run_id,
        _LIFECYCLE_CONTRACT_ID,
    )
    assert state is not None
    assert state.lifecycle_state == "applying"
    assert state.lifecycle_reason == "interrupted_restore_failed"
    assert history_db.get_fix_backup(
        run_id,
        _LIFECYCLE_CONTRACT_ID,
    ) is not None

    failed = history_db.get_run_record(successor_id)
    assert failed is not None
    assert failed.status == "failed"
    assert failed.reverification_outcome == "rollback_failed"
    assert failed.reverification_reason == "interrupted_restore_failed"


def test_startup_recovery_completes_confirmed_successor(
    tmp_path,
    monkeypatch,
):
    run_id, readme = _run_with_fix(tmp_path, monkeypatch)
    assert _approve(run_id).status_code == 200
    backup = readme.read_bytes().decode("utf-8")

    assert history_db.set_fix_lifecycle(
        run_id,
        _LIFECYCLE_CONTRACT_ID,
        "applying",
        expected_states=("approved",),
        backup_content=backup,
    )
    updated = b"Requires Node.js 20+\n"
    readme.write_bytes(updated)

    successor_id = history_db.new_history_run_id()
    successor = create_run_record(
        run_id=successor_id,
        repository_path=readme.parent,
        documentation=["README.md"],
        documentation_scope="selected",
        status="completed",
        trust_score=100.0,
        origin_run_id=run_id,
        target_contract_id=_LIFECYCLE_CONTRACT_ID,
        reverification_outcome="confirmed",
    )
    history_db.save_run_record(
        successor,
        branch="main",
        run_type="reverify",
    )

    recovered_count = reverification.recover_interrupted_fixes()
    assert recovered_count == 1
    assert readme.read_bytes() == updated
    state = history_db.get_fix_state(run_id, _LIFECYCLE_CONTRACT_ID)
    assert state is not None
    assert state.lifecycle_state == "confirmed"
    assert history_db.get_run_record(successor_id).status == "completed"


# ---------------------------------------------------------------------------
# Roadmap A4c: legacy adapter deprecation headers and final compatibility
# ---------------------------------------------------------------------------

_EXPECTED_DEPRECATION = "@1797897600"  # 2026-12-22T00:00:00Z


def _assert_legacy_headers(response, successor_path: str) -> None:
    assert response.headers["Deprecation"] == _EXPECTED_DEPRECATION
    assert response.headers["Link"] == (
        f'<{successor_path}>; rel="successor-version"'
    )
    assert "Warning" not in response.headers


def _deprecation_repo(tmp_path: Path) -> tuple[Path, Path]:
    repo = tmp_path / "deprecation_repo"
    repo.mkdir()
    readme = repo / "README.md"
    readme.write_text("Requires Node.js 18+\n", encoding="utf-8")
    return repo, readme


def _two_fix_result() -> PipelineResult:
    def fix(contract_id: str) -> FixSuggestion:
        return FixSuggestion(
            contract_id=contract_id,
            area="runtime_requirements",
            patch_type="doc_edit",
            target_file="README.md",
            description="Update the documented Node.js version.",
            diff=(
                "--- a/README.md\n"
                "+++ b/README.md\n"
                "@@ -1,1 +1,1 @@\n"
                "-Requires Node.js 18+\n"
                "+Requires Node.js 20+"
            ),
            raw_fix="Requires Node.js 20+",
        )

    contracts = [_contract("DEP-A"), _contract("DEP-B")]
    return PipelineResult(
        contracts=contracts,
        fixes=[fix("DEP-A"), fix("DEP-B")],
        reverification=None,
        summary=VerificationSummary(
            total=2,
            passed=0,
            failed=2,
            warnings=0,
        ),
        trust_score=0.0,
        trust_score_after=None,
        elapsed_seconds=0.0,
    )


def _fresh_pass_result(contract_id: str) -> PipelineResult:
    passed = _contract(
        contract_id,
        claim="Requires Node.js 20+",
        status="pass",
    )
    return _pipeline_result([passed])


def test_deprecation_header_is_structured_field_date_and_no_warning():
    response = client.get("/history")

    assert response.status_code == 200
    deprecation = response.headers["Deprecation"]
    assert re.fullmatch(r"@[0-9]+", deprecation)
    assert deprecation == _EXPECTED_DEPRECATION
    assert datetime.fromtimestamp(
        int(deprecation[1:]),
        tz=timezone.utc,
    ) == datetime(2026, 12, 22, tzinfo=timezone.utc)
    assert "Warning" not in response.headers


def test_legacy_routes_emit_headers_and_preserve_response_shapes(
    tmp_path,
    monkeypatch,
):
    repo, readme = _deprecation_repo(tmp_path)
    monkeypatch.setattr(
        "app.runs.service.run_orchestration_pipeline",
        lambda **_: _two_fix_result(),
    )

    verify = client.post("/verify", json=_payload(repo))
    assert verify.status_code == 200
    verify_body = verify.json()
    run_id = verify_body.get("run_id")
    if run_id is None:
        run_id = client.get("/runs").json()[0]["run_id"]
    # The legacy completed response keeps its historical shape.
    assert verify_body["status"] == "completed"
    assert verify_body["repository"] == str(repo)
    assert len(verify_body["contracts"]) == 2
    assert len(verify_body["fixes"]) == 2
    assert verify_body["reverification"] is None
    assert verify_body["trust_score_after"] is None
    _assert_legacy_headers(verify, f"/runs/{run_id}")

    status = client.get("/verify/status")
    assert status.status_code == 200
    assert status.json()["status"] == "complete"
    _assert_legacy_headers(status, f"/runs/{run_id}")

    contracts = client.get("/contracts")
    assert contracts.status_code == 200
    assert [c["id"] for c in contracts.json()] == ["DEP-A", "DEP-B"]
    _assert_legacy_headers(contracts, f"/runs/{run_id}/contracts")

    one = client.get("/contracts/DEP-A")
    assert one.status_code == 200
    assert one.json()["id"] == "DEP-A"
    _assert_legacy_headers(one, f"/runs/{run_id}/contracts/DEP-A")

    fixes = client.get("/fixes")
    assert fixes.status_code == 200
    assert [f["contract_id"] for f in fixes.json()] == ["DEP-A", "DEP-B"]
    _assert_legacy_headers(fixes, f"/runs/{run_id}/fixes")

    score = client.get("/trust-score")
    assert score.status_code == 200
    assert score.json()["score"] == 0.0
    _assert_legacy_headers(score, f"/runs/{run_id}/trust-score")

    approved = client.post("/approve/DEP-A")
    assert approved.status_code == 200
    assert approved.json()["approvalStatus"] == "approved"
    _assert_legacy_headers(
        approved,
        f"/runs/{run_id}/contracts/DEP-A/approve",
    )

    rejected = client.post("/reject/DEP-B")
    assert rejected.status_code == 200
    assert rejected.json()["approvalStatus"] == "rejected"
    _assert_legacy_headers(
        rejected,
        f"/runs/{run_id}/contracts/DEP-B/reject",
    )

    history = client.get("/history")
    assert history.status_code == 200
    assert len(history.json()) == 1
    _assert_legacy_headers(history, "/runs")

    fresh = _fresh_pass_result("DEP-A")
    monkeypatch.setattr(
        "app.runs.reverification.run_orchestration_pipeline",
        lambda **_: fresh,
    )
    reverified = client.post("/reverify/DEP-A")
    assert reverified.status_code == 200
    body = reverified.json()
    successor_id = body["run_id"]
    # Legacy re-verification keeps its historical synchronous response shape.
    assert successor_id != run_id
    assert body["origin_run_id"] == run_id
    assert body["contract_id"] == "DEP-A"
    assert body["verified_contract_id"] == "DEP-A"
    assert body["verified_from_disk"] is True
    assert body["file_changed"] is True
    assert body["target_file"] == "README.md"
    assert body["applied_fix_count"] == 1
    assert body["summary"]["passed"] == 1
    assert body["coverage"] is not None
    assert readme.read_text(encoding="utf-8") == "Requires Node.js 20+\n"
    _assert_legacy_headers(
        reverified,
        f"/runs/{run_id}/contracts/DEP-A/reverify",
    )

    # The successor run is now the latest run for every legacy adapter, and
    # the adapters do not fall back to the origin run.
    successor_status = client.get("/verify/status")
    assert successor_status.json()["status"] == "complete"
    _assert_legacy_headers(successor_status, f"/runs/{successor_id}")

    latest_contracts = client.get("/contracts")
    assert [c["id"] for c in latest_contracts.json()] == ["DEP-A"]
    _assert_legacy_headers(
        latest_contracts,
        f"/runs/{successor_id}/contracts",
    )

    latest_contract = client.get("/contracts/DEP-A")
    assert latest_contract.status_code == 200
    assert latest_contract.json()["status"] == "pass"
    assert latest_contract.json()["reverified"] is True
    _assert_legacy_headers(
        latest_contract,
        f"/runs/{successor_id}/contracts/DEP-A",
    )

    origin_only = client.get("/contracts/DEP-B")
    assert origin_only.status_code == 404
    _assert_legacy_headers(
        origin_only,
        f"/runs/{successor_id}/contracts/DEP-B",
    )

    latest_fixes = client.get("/fixes")
    assert latest_fixes.json() == []
    _assert_legacy_headers(latest_fixes, f"/runs/{successor_id}/fixes")

    latest_score = client.get("/trust-score")
    assert latest_score.json()["score"] == 100.0
    _assert_legacy_headers(
        latest_score,
        f"/runs/{successor_id}/trust-score",
    )

    # The origin run remains intact and is still addressable canonically.
    origin = client.get(f"/runs/{run_id}/contracts").json()
    assert {c["id"] for c in origin} == {"DEP-A", "DEP-B"}


def test_legacy_verify_202_preserves_location_with_deprecation_headers():
    class ManualExecutor:
        synchronous = False

        def __init__(self):
            self.tasks = []

        def submit(self, task):
            self.tasks.append(task)

            class Handle:
                synchronous = False

                def wait(self):
                    return None

            return Handle()

    manual = ManualExecutor()
    execution.set_executor(manual)

    response = client.post("/verify", json=_payload(SAMPLE_REPO))

    assert response.status_code == 202
    assert response.json() == {
        "status": "running",
        "repository": str(SAMPLE_REPO),
    }
    assert len(manual.tasks) == 1
    location = response.headers["Location"]
    assert location.startswith("/runs/")
    run_id = location.rsplit("/", 1)[1]
    _assert_legacy_headers(response, f"/runs/{run_id}")
    assert "Warning" not in response.headers


def test_legacy_no_run_keeps_404_and_collection_link():
    routes = (
        ("GET", "/contracts"),
        ("GET", "/contracts/DP-001"),
        ("GET", "/fixes"),
        ("GET", "/trust-score"),
        ("POST", "/approve/DP-001"),
        ("POST", "/reject/DP-001"),
        ("POST", "/reverify/DP-001"),
    )
    for method, path in routes:
        response = client.request(method, path)
        assert response.status_code == 404
        assert response.json() == {
            "detail": "No verification run exists in this process."
        }
        _assert_legacy_headers(response, "/runs")

    status = client.get("/verify/status")
    assert status.status_code == 200
    assert status.json()["status"] == "idle"
    _assert_legacy_headers(status, "/runs")

    history = client.get("/history")
    assert history.status_code == 200
    assert history.json() == []
    _assert_legacy_headers(history, "/runs")


def test_legacy_validation_errors_carry_headers_without_inventing_run():
    missing_body = client.post("/verify", json={})
    assert missing_body.status_code == 422
    _assert_legacy_headers(missing_body, "/runs")

    bad_limit = client.get("/history?limit=0")
    assert bad_limit.status_code == 422
    _assert_legacy_headers(bad_limit, "/runs")


def test_legacy_unhandled_exception_returns_logged_500_with_headers(
    monkeypatch,
    caplog,
):
    def fail_history_read(**_kwargs):
        raise RuntimeError("private storage detail")

    monkeypatch.setattr(history_db, "get_history", fail_history_read)

    with caplog.at_level("ERROR", logger="app.main"):
        response = client.get("/history")

    assert response.status_code == 500
    assert response.text == "Internal Server Error"
    assert "private storage detail" not in response.text
    _assert_legacy_headers(response, "/runs")
    assert "Unhandled exception while handling legacy route /history" in caplog.text


def test_legacy_stale_pointer_does_not_return_deleted_run_data():
    run_id = _start_run()
    _assert_legacy_headers(
        client.get("/contracts"),
        f"/runs/{run_id}/contracts",
    )

    history_db.clear_history()

    response = client.get("/contracts")
    assert response.status_code == 404
    assert response.json() == {
        "detail": "No verification run exists in this process."
    }
    _assert_legacy_headers(response, "/runs")


def test_legacy_adapters_resolve_latest_run_without_cross_run_leak(tmp_path):
    repo_a = SAMPLE_REPO
    repo_b = _copy_sample_repository(tmp_path)
    readme_b = repo_b / "README.md"
    readme_b.write_text(
        readme_b.read_text(encoding="utf-8").replace(
            "Node.js 18+",
            "Node.js 16+",
        ),
        encoding="utf-8",
    )

    first = client.post("/verify", json=_payload(repo_a))
    assert first.status_code == 200
    run_a = client.get("/runs").json()[0]["run_id"]

    second = client.post("/verify", json=_payload(repo_b))
    assert second.status_code == 200
    run_b = client.get("/runs").json()[0]["run_id"]
    assert run_b != run_a
    _assert_legacy_headers(second, f"/runs/{run_b}")

    latest = client.get("/contracts")
    assert any(
        "Node.js 16+" in contract["claim"]
        for contract in latest.json()
    )
    assert not any(
        "Node.js 18+" in contract["claim"]
        for contract in latest.json()
    )
    _assert_legacy_headers(latest, f"/runs/{run_b}/contracts")

    contracts_a = client.get(f"/runs/{run_a}/contracts").json()
    contracts_b = client.get(f"/runs/{run_b}/contracts").json()
    only_in_a = {c["id"] for c in contracts_a} - {
        c["id"] for c in contracts_b
    }
    assert only_in_a
    leak = client.get(f"/contracts/{sorted(only_in_a)[0]}")
    assert leak.status_code == 404
    _assert_legacy_headers(
        leak,
        f"/runs/{run_b}/contracts/{sorted(only_in_a)[0]}",
    )


def test_canonical_routes_do_not_emit_legacy_deprecation_headers():
    run_id = _start_run()
    for path in (
        "/runs",
        f"/runs/{run_id}",
        f"/runs/{run_id}/contracts",
        f"/runs/{run_id}/fixes",
        f"/runs/{run_id}/trust-score",
    ):
        response = client.get(path)
        assert response.status_code == 200
        assert "Deprecation" not in response.headers
        assert "Link" not in response.headers
        assert "Warning" not in response.headers
