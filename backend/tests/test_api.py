"""API integration tests for the legacy global routes.

Uses FastAPI's synchronous TestClient throughout. The autouse fixture stores one
completed seed run in ``history_db`` and makes it the latest run, so the legacy
adapters have deterministic run-scoped data and tests are independent of
execution order.

Implementation requirements this file encodes:
  - Legacy global routes resolve the latest stored run; they do not use a
    separate in-memory store.
  - POST /approve/{id} and POST /reject/{id} return the updated DocumentationContract.
"""
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api import verify as verify_api
from app.core.models import (
    DocumentationContract,
    FixSuggestion,
    VerificationSummary,
)
from app.core.run_record import create_run_record
from app.main import app
from app.orchestration.pipeline import PipelineResult
from app.storage import db as store
from app.storage import history_db, repository, run_state
from app.verification.coverage import build_coverage
from app.verification.trust_score import calculate_trust_score


@pytest.fixture(autouse=True)
def reseed_store():
    """Create one stored seed run before every legacy-route test."""

    history_db.clear_history()
    run_state.clear()
    verify_api.reset_state()

    contracts = store.seed_contracts()
    summary = VerificationSummary(
        total=len(contracts),
        passed=sum(1 for c in contracts if c.status == "pass"),
        failed=sum(1 for c in contracts if c.status == "fail"),
        warnings=sum(1 for c in contracts if c.status == "warning"),
    )
    coverage = build_coverage(
        contracts,
        documentation=[],
        scope="repository_default",
    )
    created = datetime.now(timezone.utc)

    record = create_run_record(
        run_id="run-test-seed",
        repository_path=Path(__file__).resolve().parents[2],
        documentation=[],
        documentation_scope="repository_default",
        status="completed",
        summary=summary,
        trust_score=calculate_trust_score(contracts),
        coverage=coverage,
        created_at=created,
        finished_at=created,
    )

    history_db.save_run_record(record, branch="main", run_type="verify")
    history_db.save_contracts(record.run_id, contracts)
    run_state.set_latest_run_id(record.run_id)

    yield

    history_db.clear_history()
    run_state.clear()
    verify_api.reset_state()


client = TestClient(app)


# ---------------------------------------------------------------------------
# GET /health
# ---------------------------------------------------------------------------

def test_health_returns_200():
    r = client.get("/health")
    assert r.status_code == 200


def test_health_returns_status_ok():
    r = client.get("/health")
    assert r.json() == {"status": "ok"}


# ---------------------------------------------------------------------------
# GET /contracts
# ---------------------------------------------------------------------------

def test_get_contracts_returns_200():
    r = client.get("/contracts")
    assert r.status_code == 200


def test_get_contracts_returns_list():
    r = client.get("/contracts")
    assert isinstance(r.json(), list)


def test_get_contracts_list_is_not_empty():
    r = client.get("/contracts")
    assert len(r.json()) > 0


# ---------------------------------------------------------------------------
# GET /contracts/{id}
# ---------------------------------------------------------------------------

def test_get_contract_dp001_returns_200():
    r = client.get("/contracts/DP-001")
    assert r.status_code == 200


def test_get_contract_dp001_id_field():
    r = client.get("/contracts/DP-001")
    assert r.json()["id"] == "DP-001"


def test_get_contract_dp001_area_field():
    r = client.get("/contracts/DP-001")
    assert r.json()["area"] == "runtime_requirements"


def test_get_contract_dp001_source_field():
    r = client.get("/contracts/DP-001")
    assert r.json()["source"] == "README.md#L42"


def test_get_contract_dp001_claim_field():
    r = client.get("/contracts/DP-001")
    assert r.json()["claim"] == "Requires Node.js 18+"


def test_get_contract_dp001_expected_field():
    r = client.get("/contracts/DP-001")
    assert r.json()["expected"] == "Node.js >=18"


def test_get_contract_dp001_actual_field():
    r = client.get("/contracts/DP-001")
    assert r.json()["actual"] == "Node.js >=20"


def test_get_contract_dp001_status_field():
    r = client.get("/contracts/DP-001")
    assert r.json()["status"] == "fail"


def test_get_contract_dp001_evidence_field():
    r = client.get("/contracts/DP-001")
    assert isinstance(r.json()["evidence"], str)
    assert len(r.json()["evidence"]) > 0


def test_get_contract_dp001_suggested_fix_snake_case():
    """Frontend expects suggested_fix (snake_case), never suggestedFix."""
    body = client.get("/contracts/DP-001").json()
    assert "suggested_fix" in body
    assert "suggestedFix" not in body


def test_get_contract_dp001_approvalStatus_camelcase():
    """Frontend expects approvalStatus (camelCase), never approval_status."""
    body = client.get("/contracts/DP-001").json()
    assert "approvalStatus" in body
    assert "approval_status" not in body
    assert body["approvalStatus"] == "pending"


def test_get_contract_dp001_approved_field():
    r = client.get("/contracts/DP-001")
    assert r.json()["approved"] is False


def test_get_contract_dp001_reverified_field():
    r = client.get("/contracts/DP-001")
    assert r.json()["reverified"] is False


def test_get_contract_dp001_optional_evidence_field_names():
    """Frontend expects camelCase evidence field names, never snake_case."""
    body = client.get("/contracts/DP-001").json()

    assert "evidenceFile" in body
    assert "evidence_file" not in body

    assert "evidenceLines" in body
    assert "evidence_lines" not in body

    assert "evidenceSnippet" in body
    assert "evidence_snippet" not in body


def test_get_contract_not_found_returns_404():
    r = client.get("/contracts/NONEXISTENT")
    assert r.status_code == 404


# ---------------------------------------------------------------------------
# POST /verify
# ---------------------------------------------------------------------------

def test_verify_rejects_github_url_with_local_path_guidance():
    payload = {
        "repository": "https://github.com/example/repo",
        "branch": "main",
        "documentation": ["README.md"],
    }

    r = client.post("/verify", json=payload)

    assert r.status_code == 422
    assert "local directory" in r.json()["detail"]
    assert "GitHub URLs are not supported" in r.json()["detail"]
    status = client.get("/verify/status").json()
    assert status["status"] == "error"
    assert status["error"] == r.json()["detail"]


def test_verify_rejects_missing_local_directory(tmp_path):
    response = client.post(
        "/verify",
        json={
            "repository": str(tmp_path / "missing"),
            "branch": "main",
            "documentation": ["README.md"],
        },
    )

    assert response.status_code == 422
    assert "not a local directory" in response.json()["detail"]


def test_verify_rejects_documentation_path_outside_repository(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "README.md").write_text("A project", encoding="utf-8")

    response = client.post(
        "/verify",
        json={
            "repository": str(repo),
            "branch": "main",
            "documentation": ["../README.md"],
        },
    )

    assert response.status_code == 422
    assert "escapes the repository" in response.json()["detail"]


def test_verify_uses_only_selected_documentation_files():
    sample_repo = Path(__file__).resolve().parents[2] / "sample_repo"
    response = client.post(
        "/verify",
        json={
            "repository": str(sample_repo),
            "branch": "main",
            "documentation": ["README.md"],
        },
    )

    assert response.status_code == 200
    contracts = response.json()["contracts"]
    assert any(
        contract["source"].startswith("README.md#")
        for contract in contracts
    )
    assert any(
        contract["area"] == "runtime_requirements"
        for contract in contracts
    )
    assert not any(
        contract["source"].startswith("docs/api.md#")
        for contract in contracts
    )
    context = repository.get_verification_context()
    assert context is not None
    assert context.documentation == ["README.md"]


def test_verify_missing_body_returns_422():
    r = client.post("/verify", json={})

    assert r.status_code == 422


def test_verify_local_sample_repo_returns_completed_results():
    sample_repo = Path(__file__).resolve().parents[2] / "sample_repo"

    payload = {
        "repository": str(sample_repo),
        "branch": "main",
        "documentation": ["README.md", "docs/api.md"],
    }

    response = client.post("/verify", json=payload)

    assert response.status_code == 200

    body = response.json()

    assert body["status"] == "completed"

    contracts = body["contracts"]

    assert len(contracts) > 0

    assert {
        contract["area"]
        for contract in contracts
    } == {
        "runtime_requirements",
        "commands",
        "config_env",
        "api_docs",
    }

    assert body["summary"]["total"] == len(contracts)

    assert (
        body["summary"]["passed"]
        + body["summary"]["failed"]
        + body["summary"]["warnings"]
        == body["summary"]["total"]
    )

    assert isinstance(body["fixes"], list)

    assert isinstance(body["trust_score"], float)

    assert 0.0 <= body["trust_score"] <= 100.0

    # No post-fix score exists until an approved fix is applied and checked.
    assert body["trust_score_after"] is None

    assert body["reverification"] is None

    assert "elapsed_seconds" in body


def test_verify_response_reports_selected_coverage():
    sample_repo = Path(__file__).resolve().parents[2] / "sample_repo"

    response = client.post(
        "/verify",
        json={
            "repository": str(sample_repo),
            "branch": "main",
            "documentation": ["README.md", "docs/api.md"],
        },
    )

    assert response.status_code == 200

    body = response.json()
    coverage = body["coverage"]

    assert coverage["documentation"] == ["README.md", "docs/api.md"]
    assert coverage["documentation_scope"] == "selected"
    assert coverage["generated_results"] == body["summary"]["total"]
    assert [category["area"] for category in coverage["categories"]] == [
        "runtime_requirements",
        "commands",
        "config_env",
        "api_docs",
    ]


def test_verify_status_reports_coverage_after_completion():
    sample_repo = Path(__file__).resolve().parents[2] / "sample_repo"

    response = client.post(
        "/verify",
        json={
            "repository": str(sample_repo),
            "branch": "main",
            "documentation": ["README.md"],
        },
    )

    assert response.status_code == 200

    status = client.get("/verify/status").json()

    assert status["status"] == "complete"
    assert status["coverage"]["documentation"] == ["README.md"]
    assert status["coverage"]["documentation_scope"] == "selected"
    assert status["coverage"]["generated_results"] == response.json()["summary"]["total"]


def test_verify_reports_no_checkable_results_without_generated_contracts(tmp_path):
    (tmp_path / "README.md").write_text(
        "# Notes\n\nThis file only contains ordinary prose.\n",
        encoding="utf-8",
    )

    response = client.post(
        "/verify",
        json={
            "repository": str(tmp_path),
            "branch": "main",
            "documentation": ["README.md"],
        },
    )

    assert response.status_code == 200

    coverage = response.json()["coverage"]

    assert coverage["generated_results"] == 0
    assert coverage["documentation"] == ["README.md"]
    assert all(
        category["generated_results"] == 0
        and category["outcome"] == "no_checkable_results"
        for category in coverage["categories"]
    )


def test_verify_initial_run_does_not_auto_approve_or_reverify():
    sample_repo = Path(__file__).resolve().parents[2] / "sample_repo"

    payload = {
        "repository": str(sample_repo),
        "branch": "main",
        "documentation": ["README.md", "docs/api.md"],
    }

    response = client.post("/verify", json=payload)

    assert response.status_code == 200

    body = response.json()

    contracts = body["contracts"]

    assert len(contracts) > 0

    for contract in contracts:
        assert contract["approved"] is False
        assert contract["approvalStatus"] == "pending"
        assert contract["reverified"] is False

    persisted = repository.get_all_contracts()

    assert len(persisted) > 0

    for contract in persisted:
        assert contract.approved is False
        assert contract.approvalStatus == "pending"
        assert contract.reverified is False


def test_verify_status_does_not_publish_post_fix_score():
    sample_repo = Path(__file__).resolve().parents[2] / "sample_repo"

    response = client.post(
        "/verify",
        json={
            "repository": str(sample_repo),
            "branch": "main",
            "documentation": ["README.md", "docs/api.md"],
        },
    )

    assert response.status_code == 200

    status = client.get("/verify/status").json()

    assert status["status"] == "complete"
    assert status["trust_score_after"] is None


def test_verify_local_sample_repo_persists_verified_contracts():
    sample_repo = Path(__file__).resolve().parents[2] / "sample_repo"

    payload = {
        "repository": str(sample_repo),
        "branch": "main",
        "documentation": ["README.md", "docs/api.md"],
    }

    verify_response = client.post("/verify", json=payload)

    assert verify_response.status_code == 200

    verified_contracts = verify_response.json()["contracts"]

    contracts_response = client.get("/contracts")

    assert contracts_response.status_code == 200

    persisted_contracts = contracts_response.json()

    assert len(persisted_contracts) == len(verified_contracts)

    assert {
        contract["id"]
        for contract in persisted_contracts
    } == {
        contract["id"]
        for contract in verified_contracts
    }

    assert len(persisted_contracts) > 0

    assert {
        contract["area"]
        for contract in persisted_contracts
    } == {
        "runtime_requirements",
        "commands",
        "config_env",
        "api_docs",
    }


def test_verify_persists_generated_fixes():
    sample_repo = Path(__file__).resolve().parents[2] / "sample_repo"

    payload = {
        "repository": str(sample_repo),
        "branch": "main",
        "documentation": ["README.md"],
    }

    response = client.post("/verify", json=payload)

    assert response.status_code == 200

    fixes = response.json()["fixes"]

    assert len(fixes) > 0

    for fix in fixes:
        stored_fix = repository.get_fix(
            fix["contract_id"]
        )

        assert stored_fix is not None
        assert stored_fix.contract_id == fix["contract_id"]
        assert stored_fix.target_file == fix["target_file"]


def test_verify_persists_verification_context():
    sample_repo = Path(__file__).resolve().parents[2] / "sample_repo"

    payload = {
        "repository": str(sample_repo),
        "branch": "main",
        "documentation": ["README.md"],
    }

    response = client.post("/verify", json=payload)

    assert response.status_code == 200

    context = repository.get_verification_context()

    assert context is not None

    assert (
        Path(context.repository_path)
        == sample_repo.resolve()
    )
    assert context.documentation == ["README.md"]


# ---------------------------------------------------------------------------
# POST /approve/{id}
# ---------------------------------------------------------------------------

def test_approve_dp001_returns_200():
    r = client.post("/approve/DP-001")

    assert r.status_code == 200


def test_approve_dp001_sets_approvalStatus():
    body = client.post("/approve/DP-001").json()

    assert body["approvalStatus"] == "approved"


def test_approve_dp001_sets_approved_true():
    body = client.post("/approve/DP-001").json()

    assert body["approved"] is True


def test_approve_returns_full_contract():
    """Endpoint must return the full updated DocumentationContract, not just a status."""
    body = client.post("/approve/DP-001").json()

    assert body["id"] == "DP-001"
    assert body["status"] == "fail"
    assert body["reverified"] is False


def test_approve_not_found_returns_404():
    r = client.post("/approve/NONEXISTENT")

    assert r.status_code == 404


def test_approve_persists_across_requests():
    client.post("/approve/DP-001")

    body = client.get("/contracts/DP-001").json()

    assert body["approvalStatus"] == "approved"
    assert body["approved"] is True


def test_approve_does_not_change_trust_score():
    before = client.get("/trust-score").json()["score"]

    response = client.post("/approve/DP-001")
    assert response.status_code == 200

    after = client.get("/trust-score").json()["score"]

    assert after == before


# ---------------------------------------------------------------------------
# POST /reverify/{id}
# ---------------------------------------------------------------------------

def _iter_registered_routes(routes):
    for route in routes:
        original = getattr(route, "original_router", None)
        if original is not None:
            yield from _iter_registered_routes(original.routes)
            continue
        yield route


def test_exactly_one_post_reverify_route_is_registered():
    matches = [
        route
        for route in _iter_registered_routes(app.routes)
        if getattr(route, "path", None) == "/reverify/{contract_id}"
        and "POST" in getattr(route, "methods", set())
    ]

    assert len(matches) == 1


def _runtime_fix(
    *,
    contract_id: str = "DP-001",
    target_file: str = "README.md",
    old: str = "Requires Node.js 18+",
    new: str = "Requires Node.js 20+",
) -> FixSuggestion:
    return FixSuggestion(
        contract_id=contract_id,
        area="runtime_requirements",
        patch_type="doc_edit",
        target_file=target_file,
        description="Update the documented Node.js version.",
        diff=(
            f"--- a/{target_file}\n"
            f"+++ b/{target_file}\n"
            "@@ -1,1 +1,1 @@\n"
            f"-{old}\n"
            f"+{new}"
        ),
        raw_fix=new,
    )


def _prepare_repo_with_fix(tmp_path: Path) -> tuple[Path, Path]:
    """Create a tiny repo, store its context and a fix for DP-001."""

    repo = tmp_path / "repo"
    repo.mkdir()

    readme = repo / "README.md"
    readme.write_text(
        "Requires Node.js 18+\n",
        encoding="utf-8",
    )

    repository.set_verification_context(
        repository_path=str(repo),
    )
    repository.replace_fixes([_runtime_fix()])

    return repo, readme


def _fresh_failing_result() -> PipelineResult:
    return PipelineResult(
        contracts=[
            DocumentationContract(
                id="FRESH-001",
                area="runtime_requirements",
                source="README.md#L42",
                claim="Requires Node.js 18+",
                expected="Node.js >=18",
                actual="Node.js >=20",
                status="fail",
                evidence="The fresh scan still reports a mismatch.",
                suggested_fix="Update the docs.",
                approvalStatus="pending",
                approved=False,
                reverified=False,
            )
        ],
        fixes=[],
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


def test_reverify_nonexistent_contract_returns_404():
    response = client.post("/reverify/NONEXISTENT")

    assert response.status_code == 404


def test_reverify_pending_contract_returns_409():
    response = client.post("/reverify/DP-001")

    assert response.status_code == 409


def test_reverify_rejected_contract_returns_409():
    reject_response = client.post("/reject/DP-001")

    assert reject_response.status_code == 200

    response = client.post("/reverify/DP-001")

    assert response.status_code == 409


def test_reverify_approved_without_stored_fix_returns_409():
    approved = client.post("/approve/DP-001")

    assert approved.status_code == 200

    response = client.post("/reverify/DP-001")

    assert response.status_code == 409
    assert "No stored fix" in response.json()["detail"]


def test_reverify_without_verification_context_returns_409():
    repository.replace_fixes([_runtime_fix()])

    approved = client.post("/approve/DP-001")

    assert approved.status_code == 200

    response = client.post("/reverify/DP-001")

    assert response.status_code == 409
    assert "No verification context" in response.json()["detail"]


def test_approve_does_not_apply_fix_or_change_verification_state(
    tmp_path: Path,
):
    repo, readme = _prepare_repo_with_fix(tmp_path)

    before = readme.read_text(encoding="utf-8")

    response = client.post("/approve/DP-001")

    assert response.status_code == 200

    body = response.json()

    assert body["status"] == "fail"
    assert body["reverified"] is False
    assert body["approved"] is True
    assert body["approvalStatus"] == "approved"

    # Approval alone must never write to the repository.
    assert readme.read_text(encoding="utf-8") == before

    persisted = repository.get_contract("DP-001")

    assert persisted is not None
    assert persisted.status == "fail"
    assert persisted.reverified is False
    assert persisted.approved is True


def test_reverify_approved_verified_contract_accepts_request(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    import shutil

    source_root = Path(__file__).resolve().parents[2]

    source_sample = source_root / "sample_repo"
    source_backend = source_root / "backend"

    workspace = tmp_path / "workspace"

    sample_repo = workspace / "sample_repo"
    backend_copy = workspace / "backend"

    shutil.copytree(
        source_sample,
        sample_repo,
    )

    shutil.copytree(
        source_backend / "app",
        backend_copy / "app",
    )

    verify_response = client.post(
        "/verify",
        json={
            "repository": str(sample_repo),
            "branch": "main",
            "documentation": ["README.md"],
        },
    )

    assert verify_response.status_code == 200

    fixes = verify_response.json()["fixes"]

    assert len(fixes) > 0

    selected_fix = fixes[0]

    contract_id = selected_fix["contract_id"]

    original_contract = repository.get_contract(contract_id)

    assert original_contract is not None
    assert original_contract.approved is False
    assert original_contract.reverified is False

    target_file = (
        sample_repo
        / selected_fix["target_file"]
    )

    before_content = target_file.read_text(
        encoding="utf-8"
    )

    approve_response = client.post(
        f"/approve/{contract_id}"
    )

    assert approve_response.status_code == 200

    from app.runs import reverification as reverify_api

    original_pipeline = reverify_api.run_orchestration_pipeline
    pipeline_documentation: list[str] | None = None

    def capture_documentation(**kwargs):
        nonlocal pipeline_documentation
        pipeline_documentation = kwargs.get("documentation")
        return original_pipeline(**kwargs)

    monkeypatch.setattr(
        reverify_api,
        "run_orchestration_pipeline",
        capture_documentation,
    )

    response = client.post(
        f"/reverify/{contract_id}"
    )

    assert response.status_code == 200
    assert pipeline_documentation == ["README.md"]

    body = response.json()

    assert body["contract_id"] == contract_id
    assert body["id"] == body["verified_contract_id"]
    assert body["area"] == original_contract.area
    assert body["source"] == original_contract.source
    assert body["status"] == "pass"
    assert body["approvalStatus"] == "approved"
    assert body["approved"] is True
    assert body["reverified"] is True
    assert body["verified_from_disk"] is True
    assert body["file_changed"] is True
    assert body["target_file"] == selected_fix["target_file"]
    assert body["evidence"]
    assert isinstance(body["trust_score_before"], float)
    assert isinstance(body["trust_score"], float)
    assert body["coverage"]["documentation"] == ["README.md"]
    assert body["coverage"]["documentation_scope"] == "selected"
    assert body["coverage"]["generated_results"] == body["summary"]["total"]

    after_content = target_file.read_text(
        encoding="utf-8"
    )

    assert after_content != before_content

    persisted = repository.get_all_contracts()

    reverified = [
        contract
        for contract in persisted
        if contract.reverified
    ]

    assert len(reverified) == 1

    persisted_match = reverified[0]

    assert persisted_match.area == original_contract.area
    assert persisted_match.source == original_contract.source
    assert persisted_match.status == "pass"
    assert persisted_match.approved is True
    assert persisted_match.approvalStatus == "approved"

    history = history_db.get_history(
        repository=str(sample_repo.resolve()),
    )

    assert len(history) >= 1
    assert history[0]["runType"] == "reverify"
    assert abs(history[0]["trustScore"] - body["trust_score"]) < 0.01
    assert history[0]["summary"] == body["summary"]

    status = client.get("/verify/status").json()
    assert status["status"] == "complete"
    assert status["trust_score_after"] == body["trust_score"]
    assert status["coverage"]["documentation"] == ["README.md"]
    assert status["coverage"]["generated_results"] == body["summary"]["total"]


def test_reverify_rolls_back_when_fresh_scan_still_fails(
    tmp_path: Path,
    monkeypatch,
):
    repo, readme = _prepare_repo_with_fix(tmp_path)

    before = readme.read_text(encoding="utf-8")

    approved = client.post("/approve/DP-001")
    assert approved.status_code == 200

    monkeypatch.setattr(
        "app.runs.reverification.run_orchestration_pipeline",
        lambda **_: _fresh_failing_result(),
    )

    response = client.post("/reverify/DP-001")

    assert response.status_code == 409

    # File must be restored exactly.
    assert readme.read_text(encoding="utf-8") == before

    # Stored state must be the pre-attempt (approved, still failing) state.
    persisted = repository.get_contract("DP-001")

    assert persisted is not None
    assert persisted.status == "fail"
    assert persisted.reverified is False
    assert persisted.approved is True

    # No reverification history may be written.
    assert history_db.get_history(
        repository=str(repo.resolve()),
    ) == []


def test_reverify_fails_safely_without_a_matching_fresh_finding(
    tmp_path: Path,
    monkeypatch,
):
    repo, readme = _prepare_repo_with_fix(tmp_path)

    before = readme.read_text(encoding="utf-8")

    approved = client.post("/approve/DP-001")
    assert approved.status_code == 200

    empty_result = PipelineResult(
        contracts=[],
        fixes=[],
        reverification=None,
        summary=VerificationSummary(
            total=0,
            passed=0,
            failed=0,
            warnings=0,
        ),
        trust_score=0.0,
        trust_score_after=None,
        elapsed_seconds=0.0,
    )

    monkeypatch.setattr(
        "app.runs.reverification.run_orchestration_pipeline",
        lambda **_: empty_result,
    )

    response = client.post("/reverify/DP-001")

    assert response.status_code == 409
    assert "could not be matched" in response.json()["detail"]

    assert readme.read_text(encoding="utf-8") == before

    persisted = repository.get_contract("DP-001")

    assert persisted is not None
    assert persisted.status == "fail"
    assert persisted.reverified is False

    assert history_db.get_history(
        repository=str(repo.resolve()),
    ) == []


def test_reverify_rejects_unrelated_pass_at_original_source_location(
    tmp_path: Path,
    monkeypatch,
):
    repo, readme = _prepare_repo_with_fix(tmp_path)
    before = readme.read_text(encoding="utf-8")

    approved = client.post("/approve/DP-001")
    assert approved.status_code == 200

    unrelated_pass = DocumentationContract(
        id="UNRELATED-PASS",
        area="runtime_requirements",
        source="README.md#L42",
        claim="An unrelated runtime claim",
        expected="Python >=3.12",
        actual="Python >=3.12",
        status="pass",
        evidence="This different claim is valid.",
        suggested_fix="",
        approvalStatus="pending",
        approved=False,
        reverified=False,
    )
    fresh_result = PipelineResult(
        contracts=[unrelated_pass],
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

    monkeypatch.setattr(
        "app.runs.reverification.run_orchestration_pipeline",
        lambda **_: fresh_result,
    )

    response = client.post("/reverify/DP-001")

    assert response.status_code == 409
    assert "could not be matched" in response.json()["detail"]
    assert readme.read_text(encoding="utf-8") == before

    persisted = repository.get_contract("DP-001")
    assert persisted is not None
    assert persisted.status == "fail"
    assert persisted.approved is True
    assert persisted.reverified is False
    assert repository.get_all_contracts() != [unrelated_pass]
    assert history_db.get_history(
        repository=str(repo.resolve()),
    ) == []


def test_reverify_rolls_back_when_fresh_scan_raises(
    tmp_path: Path,
    monkeypatch,
):
    repo, readme = _prepare_repo_with_fix(tmp_path)

    before = readme.read_text(encoding="utf-8")

    approved = client.post("/approve/DP-001")
    assert approved.status_code == 200

    def raise_pipeline(**_):
        raise RuntimeError("verification exploded")

    monkeypatch.setattr(
        "app.runs.reverification.run_orchestration_pipeline",
        raise_pipeline,
    )

    response = client.post("/reverify/DP-001")

    assert response.status_code == 500

    assert readme.read_text(encoding="utf-8") == before

    persisted = repository.get_contract("DP-001")

    assert persisted is not None
    assert persisted.status == "fail"
    assert persisted.reverified is False
    assert persisted.approved is True

    assert history_db.get_history(
        repository=str(repo.resolve()),
    ) == []


def test_reverify_removes_committed_history_if_persistence_later_fails(
    tmp_path: Path,
    monkeypatch,
):
    repo, readme = _prepare_repo_with_fix(tmp_path)
    before = readme.read_text(encoding="utf-8")

    approved = client.post("/approve/DP-001")
    assert approved.status_code == 200

    fresh_contract = DocumentationContract(
        id="FRESH-PASS",
        area="runtime_requirements",
        source="README.md#L42",
        claim="Requires Node.js 20+",
        expected="Node.js >=20",
        actual="Node.js >=20",
        status="pass",
        evidence="The updated documentation matches package.json.",
        suggested_fix="",
        approvalStatus="pending",
        approved=False,
        reverified=False,
    )
    fresh_result = PipelineResult(
        contracts=[fresh_contract],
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

    monkeypatch.setattr(
        "app.runs.reverification.run_orchestration_pipeline",
        lambda **_: fresh_result,
    )

    save_contracts = history_db.save_contracts

    def save_then_raise(*args, **kwargs):
        save_contracts(*args, **kwargs)
        raise RuntimeError("failure after contracts commit")

    monkeypatch.setattr(
        "app.storage.history_db.save_contracts",
        save_then_raise,
    )

    status_before = client.get("/verify/status").json()["trust_score_after"]
    response = client.post("/reverify/DP-001")

    assert response.status_code == 500
    assert readme.read_text(encoding="utf-8") == before

    persisted = repository.get_contract("DP-001")
    assert persisted is not None
    assert persisted.status == "fail"
    assert persisted.approved is True
    assert persisted.reverified is False
    assert history_db.get_history(
        repository=str(repo.resolve()),
    ) == []
    assert client.get("/verify/status").json()["trust_score_after"] == status_before


# ---------------------------------------------------------------------------
# POST /reject/{id}
# ---------------------------------------------------------------------------

def test_reject_dp001_returns_200():
    r = client.post("/reject/DP-001")

    assert r.status_code == 200


def test_reject_dp001_sets_approvalStatus():
    body = client.post("/reject/DP-001").json()

    assert body["approvalStatus"] == "rejected"


def test_reject_dp001_sets_approved_false():
    body = client.post("/reject/DP-001").json()

    assert body["approved"] is False


def test_reject_returns_full_contract():
    """Endpoint must return the full updated DocumentationContract, not just a status."""
    body = client.post("/reject/DP-001").json()

    assert body["id"] == "DP-001"
    assert body["status"] == "fail"


def test_reject_not_found_returns_404():
    r = client.post("/reject/NONEXISTENT")

    assert r.status_code == 404


def test_reject_persists_across_requests():
    client.post("/reject/DP-001")

    body = client.get("/contracts/DP-001").json()

    assert body["approvalStatus"] == "rejected"


def test_approve_then_reject_is_independent():
    """The fixture seeds a fresh completed run for every test."""
    body = client.post("/reject/DP-001").json()

    assert body["approvalStatus"] == "rejected"


# ---------------------------------------------------------------------------
# GET /trust-score
# ---------------------------------------------------------------------------

def test_trust_score_returns_200():
    r = client.get("/trust-score")

    assert r.status_code == 200


def test_trust_score_has_score_key():
    body = client.get("/trust-score").json()

    assert "score" in body


def test_trust_score_is_numeric():
    score = client.get("/trust-score").json()["score"]

    assert isinstance(score, (int, float))


def test_trust_score_within_range():
    score = client.get("/trust-score").json()["score"]

    assert 0.0 <= score <= 100.0


def test_trust_score_reflects_seed_data():
    """Seed mix of pass/fail/warning -> score must be strictly between 0 and 100."""
    score = client.get("/trust-score").json()["score"]

    assert 0.0 < score < 100.0