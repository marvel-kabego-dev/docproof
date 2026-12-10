"""
DocProof — sample_repo pipeline smoke test.

The pipeline is read-only: it reports initial findings and fix suggestions.
Post-fix verification only happens after a human approves a fix and the
re-verification API applies and checks the changed repository.
"""

import json
import sys
from pathlib import Path

REPO_PATH = "../sample_repo"
BACKEND_PATH = "."

try:
    from app.orchestration.pipeline import run
except ImportError as e:
    print(f"[ERROR] Could not import pipeline modules: {e}")
    sys.exit(1)


def check(label: str, condition: bool, detail: str = "") -> bool:
    status = "PASS" if condition else "FAIL"
    line = f"[{status}] {label}"
    if detail:
        line += f" — {detail}"
    print(line)
    return condition


def main() -> None:
    print(f"Running full pipeline on: {REPO_PATH}\n")
    result = run(repo_path=REPO_PATH, backend_path=BACKEND_PATH)

    all_ok = True

    ids = [c.id for c in result.contracts]
    duplicates = {cid for cid in ids if ids.count(cid) > 1}

    ok = check(
        "No duplicate contract IDs",
        len(duplicates) == 0,
        f"contracts={len(ids)}" + (f" duplicates={duplicates}" if duplicates else ""),
    )
    all_ok &= ok

    ok = check(
        "Initial verification found contracts",
        len(result.contracts) > 0,
        f"contracts={len(result.contracts)}",
    )
    all_ok &= ok

    ok = check(
        "Fixes are generated for failing contracts",
        len(result.fixes) == sum(1 for c in result.contracts if c.status == "fail"),
        f"fixes={len(result.fixes)}",
    )
    all_ok &= ok

    ok = check(
        "Initial verification does not approve or mark contracts reverified",
        all(
            not c.approved and not c.reverified and c.approvalStatus == "pending"
            for c in result.contracts
        ),
        "all contracts remain pending",
    )
    all_ok &= ok

    ok = check(
        "Post-fix verification is not run by the initial pipeline",
        result.reverification is None and result.trust_score_after is None,
        f"reverification={result.reverification!r} trust_score_after={result.trust_score_after!r}",
    )
    all_ok &= ok

    initial_claims = " | ".join(c.claim.lower() for c in result.contracts)
    expected_signals = ["node", "python", "secret_key"]
    missing_signals = [sig for sig in expected_signals if sig not in initial_claims]
    ok = check(
        "Known sample_repo mismatches detected (Node / Python / SECRET_KEY)",
        len(missing_signals) == 0,
        f"missing: {missing_signals}" if missing_signals else "all 3 detected",
    )
    all_ok &= ok

    print("\n" + "=" * 60)
    print(f"RESULT: {'ALL CHECKS PASSED' if all_ok else 'SOME CHECKS FAILED'}")
    print("=" * 60)

    out_path = Path("pipeline_test_output.json")
    out_path.write_text(json.dumps(result.model_dump(), indent=2))
    print(f"\nFull output saved to: {out_path.resolve()}")

    sys.exit(0 if all_ok else 1)


if __name__ == "__main__":
    main()
