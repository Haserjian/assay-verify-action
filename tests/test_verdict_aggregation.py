"""Run the action's real verify step against a stub `assay`.

The exit code, the outputs and the PR summary must tell the same story. In
particular the summary must show what this verifier concluded, not the verdict
the signer wrote into the pack.
"""
import json
import os
import subprocess
import textwrap
from pathlib import Path

import pytest

ACTION = Path(__file__).resolve().parents[1]

STUB = """#!/usr/bin/env python3
import json, pathlib, sys
if sys.argv[1] != "verify-pack":
    sys.exit(0)
answer = json.loads((pathlib.Path(sys.argv[2]) / "stub.json").read_text())
if "--json" in sys.argv:
    print(json.dumps(answer["json"]))
sys.exit(answer["exit"])
"""

EXIT = {"PASS": 0, "TAMPERED": 2}
CLAIM = {"PASS": "PASS", "HONEST_FAIL": "HONEST_FAIL"}


def _verify_script() -> str:
    text = (ACTION / "action.yml").read_text(encoding="utf-8")
    step = text.split("- name: Verify Proof Packs\n", 1)[1].split("\n    - name: ", 1)[0]
    return textwrap.dedent(step.split("run: |\n", 1)[1])


def _run(tmp_path, *verdicts, signer="PASS", report=None, required=True):
    """One pack per overall verdict. Every pack's own report claims `signer`."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "assay").write_text(STUB)
    (bin_dir / "assay").chmod(0o755)
    for i, verdict in enumerate(verdicts):
        pack = tmp_path / f"proof_pack_{i}"
        pack.mkdir()
        answer = {
            "integrity_verdict": "TAMPERED" if verdict == "TAMPERED" else "PASS",
            "claim_verdict": CLAIM.get(verdict, "NOT_EVALUATED"),
            "overall_verdict": verdict,
        }
        if report is not None:
            answer = report
        (pack / "stub.json").write_text(
            json.dumps({"exit": EXIT.get(verdict, 1), "json": answer})
        )
        (pack / "verify_report.json").write_text(
            json.dumps({"integrity_verdict": "PASS", "claim_verdict": signer})
        )
    out, summary = tmp_path / "out", tmp_path / "summary"
    out.touch()
    summary.touch()
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "GITHUB_OUTPUT": str(out),
        "GITHUB_STEP_SUMMARY": str(summary),
        "ACTION_PATH": str(ACTION),
        "INPUT_PACK_PATH": "proof_pack_*/",
        "INPUT_REQUIRE_CLAIM_PASS": "true" if required else "false",
        "INPUT_REQUIRE_PACK": "true",
        "INPUT_VERIFICATION_MODE": "proof_pack",
    }
    code = subprocess.run(
        ["bash", "-c", _verify_script()], cwd=tmp_path, env=env, capture_output=True
    ).returncode
    outputs = dict(
        line.split("=", 1)
        for line in out.read_text().splitlines()
        if "=" in line and line.split("=", 1)[0].isidentifier()
    )
    return code, outputs, summary.read_text()


@pytest.mark.parametrize(
    "verdicts,expected",
    [
        (["PASS"], "PASS"),
        (["INSUFFICIENT_EVIDENCE"], "INSUFFICIENT_EVIDENCE"),
        (["PASS", "INSUFFICIENT_EVIDENCE"], "INSUFFICIENT_EVIDENCE"),
        (["INSUFFICIENT_EVIDENCE", "PASS"], "INSUFFICIENT_EVIDENCE"),
        (["INSUFFICIENT_EVIDENCE", "HONEST_FAIL"], "HONEST_FAIL"),
        (["HONEST_FAIL", "INSUFFICIENT_EVIDENCE"], "HONEST_FAIL"),
        (["INSUFFICIENT_EVIDENCE", "TAMPERED"], "TAMPERED"),
        (["A_FUTURE_VERDICT"], "INSUFFICIENT_EVIDENCE"),
    ],
)
def test_overall_verdict_is_never_better_than_its_worst_pack(tmp_path, verdicts, expected):
    code, outputs, _ = _run(tmp_path, *verdicts)
    assert outputs["overall_verdict"] == expected
    assert (code == 0) == (expected == "PASS")


def test_summary_shows_this_verifiers_result_not_the_signers(tmp_path):
    code, outputs, summary = _run(tmp_path, "HONEST_FAIL", signer="PASS")
    assert code == 1
    assert (outputs["claims"], outputs["claim_verdict"]) == ("FAIL", "HONEST_FAIL")
    assert "| PASS | FAIL |" in summary
    assert "CLAIM FAIL" in summary


def test_unresolved_claims_are_named_as_such(tmp_path):
    code, outputs, summary = _run(tmp_path, "PASS", "INSUFFICIENT_EVIDENCE")
    assert code == 1
    assert (outputs["claims"], outputs["claim_verdict"]) == ("N/A", "NOT_EVALUATED")
    assert "INSUFFICIENT EVIDENCE" in summary
    assert "| PASS | N/A |" in summary


def test_unpinned_install_stays_on_1x():
    text = (ACTION / "action.yml").read_text(encoding="utf-8")
    assert 'pip install "assay-ai<2"' in text
    assert "pip install assay-ai --quiet" not in text


@pytest.mark.parametrize("verdict", ["INSUFFICIENT_EVIDENCE", "A_FUTURE_VERDICT"])
def test_unresolved_required_gate_blocks_even_on_zero_exit(tmp_path, monkeypatch, verdict):
    monkeypatch.setitem(EXIT, verdict, 0)
    code, outputs, summary = _run(tmp_path, verdict)
    assert code == 1
    assert outputs["overall_verdict"] == "INSUFFICIENT_EVIDENCE"
    assert outputs["claims"] == "N/A"
    assert "INSUFFICIENT EVIDENCE" in summary

@pytest.mark.parametrize("claim", ["NOT_EVALUATED", "FUTURE", None])
def test_required_claim_needs_an_explicit_verifier_result(tmp_path, claim):
    report = {"overall_verdict": "PASS", "integrity_verdict": "PASS"}
    if claim is not None:
        report["claim_verdict"] = claim
    code, outputs, summary = _run(tmp_path, "PASS", report=report)
    assert (code, outputs["overall_verdict"]) == (1, "INSUFFICIENT_EVIDENCE")
    assert outputs["claim_verdict"] == "NOT_EVALUATED"
    assert "| PASS | N/A |" in summary


def test_advisory_integrity_pass_does_not_imply_claim_pass(tmp_path):
    report = {"overall_verdict": "PASS", "integrity_verdict": "PASS",
              "claim_verdict": "NOT_EVALUATED"}
    code, outputs, summary = _run(tmp_path, "PASS", report=report, required=False)
    assert code == 0
    assert outputs["claims"] == "N/A"
    assert "INTACT, CLAIMS NOT EVALUATED" in summary


def test_explicit_failed_claim_wins_over_zero_exit(tmp_path):
    report = {"overall_verdict": "PASS", "integrity_verdict": "PASS",
              "claim_verdict": "HONEST_FAIL"}
    code, outputs, summary = _run(tmp_path, "PASS", report=report)
    assert (code, outputs["overall_verdict"]) == (1, "HONEST_FAIL")
    assert "CLAIM FAIL" in summary
