"""The composite action's shell step (scripts/action-check.sh), with a stub CLI."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from upgrade_impact.models import Report

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "action-check.sh"
PR = "https://github.com/acme/app/pull/7"

STUB = """#!/usr/bin/env bash
echo "$*" >> "$STUB_LOG"
if [ "$1" = check ]; then
  while [ $# -gt 0 ]; do
    if [ "$1" = --json-out ]; then cp "$STUB_REPORT" "$2"; fi
    shift
  done
  exit "${STUB_CHECK_EXIT:-0}"
fi
if [ "$1" = comment ]; then
  echo "upgrade-impact: GitHub: POST ... returned HTTP 403" >&2
  [ -n "${STUB_COMMENT_FAILS:-}" ] && exit 1
  echo "$PR_URL_OUT"
fi
"""


def _run(tmp_path: Path, **env: str) -> tuple[subprocess.CompletedProcess[str], list[str], str]:
    stub = tmp_path / "upgrade-impact"
    stub.write_text(STUB, encoding="utf-8")
    stub.chmod(0o755)
    report = tmp_path / "in.json"
    report.write_text(Report(source=PR, repository_root="/r").model_dump_json(), encoding="utf-8")
    output = tmp_path / "github_output"
    output.write_text("", encoding="utf-8")
    log = tmp_path / "log"
    base = {
        "PATH": os.environ["PATH"],
        "RUNNER_TEMP": str(tmp_path / "runner"),
        "GITHUB_OUTPUT": str(output),
        "UPGRADE_IMPACT_BIN": str(stub),
        "UPGRADE_IMPACT_PY": sys.executable,
        "INPUT_PR_URL": PR,
        "INPUT_NO_LLM": "true",
        "STUB_LOG": str(log),
        "STUB_REPORT": str(report),
        "PR_URL_OUT": f"{PR}#issuecomment-1",
        "PYTHONPATH": str(ROOT / "src"),
    }
    done = subprocess.run(
        ["bash", str(SCRIPT)],
        env={**base, **env},
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return done, calls, output.read_text(encoding="utf-8")


pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


def test_no_comment_by_default(tmp_path: Path) -> None:
    done, calls, output = _run(tmp_path)
    assert done.returncode == 0, done.stderr
    assert [c.split()[0] for c in calls] == ["check"]
    assert "verdict=unknown" in output
    assert "comment-url" not in output


@pytest.mark.parametrize(("value", "when"), [("true", "always"), ("on-impact", "impact")])
def test_comment_input_runs_the_comment_command(tmp_path: Path, value: str, when: str) -> None:
    done, calls, output = _run(tmp_path, INPUT_COMMENT=value)
    assert done.returncode == 0, done.stderr
    assert calls[1].startswith(f"comment {PR} --report ")
    assert calls[1].endswith(f"--when {when}")
    assert f"comment-url={PR}#issuecomment-1" in output


def test_a_refused_comment_warns_and_keeps_the_checks_exit_code(tmp_path: Path) -> None:
    done, _calls, output = _run(
        tmp_path, INPUT_COMMENT="true", STUB_COMMENT_FAILS="1", STUB_CHECK_EXIT="3"
    )
    assert done.returncode == 3
    assert "::warning title=upgrade-impact::could not comment" in done.stdout
    assert "comment-url" not in output
    assert "verdict=unknown" in output


def test_an_unknown_comment_value_warns_and_skips(tmp_path: Path) -> None:
    done, calls, _ = _run(tmp_path, INPUT_COMMENT="yes please")
    assert done.returncode == 0
    assert "comment must be false, true or on-impact" in done.stdout
    assert len(calls) == 1
