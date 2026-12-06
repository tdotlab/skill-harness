"""End-to-end CLI tests using Typer CliRunner."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from skill_harness.cli import app

runner = CliRunner()
FIXTURES = Path(__file__).resolve().parent / "fixtures"


def test_cli_validate_init_and_error_exit_codes(tmp_path: Path) -> None:
    res_ok = runner.invoke(app, ["validate", str(FIXTURES / "sample-skill-v1")])
    assert res_ok.exit_code == 0, res_ok.output

    # Missing runner fails with exit code 2
    res_no_runner = runner.invoke(
        app,
        ["run", str(FIXTURES / "sample-skill-v1"), "--storage-dir", str(tmp_path / ".sh")],
    )
    assert res_no_runner.exit_code == 2

    # init creates 10-prompt suite
    new_skill = tmp_path / "my-skill"
    new_skill.mkdir()
    (new_skill / "SKILL.md").write_text(
        "---\nname: my-skill\ndescription: Use when testing init\n---\nInstructions.\n",
        encoding="utf-8",
    )
    res_init = runner.invoke(app, ["init", str(new_skill), "--prompts", "10"])
    assert res_init.exit_code == 0, res_init.output
    assert (new_skill / "evals.yaml").is_file()

    res_val_new = runner.invoke(app, ["validate", str(new_skill)])
    assert res_val_new.exit_code == 0, res_val_new.output


def test_cli_ab_baseline_regression_gate_and_html_diff(tmp_path: Path) -> None:
    sdir = tmp_path / ".skill-harness"

    # 1. Run A/B on v1
    res_ab = runner.invoke(
        app,
        [
            "run",
            str(FIXTURES / "sample-skill-v1"),
            "--runner",
            "mock",
            "--mode",
            "ab",
            "--format",
            "json",
            "--storage-dir",
            str(sdir),
        ],
    )
    assert res_ab.exit_code == 0, res_ab.output
    ab_data = json.loads(res_ab.output)
    assert ab_data["lift_pass_rate"] > 0
    v1_run_id = ab_data["with_skill_run"]["metadata"]["run_id"]

    # 2. Pin v1 as default baseline
    res_pin = runner.invoke(
        app, ["baseline", "set", v1_run_id, "--storage-dir", str(sdir)]
    )
    assert res_pin.exit_code == 0, res_pin.output

    res_blist = runner.invoke(
        app, ["baseline", "list", "--format", "json", "--storage-dir", str(sdir)]
    )
    assert res_blist.exit_code == 0
    assert v1_run_id in res_blist.output

    # 3. v2-regressed fails regression gate (exit code 1)
    res_reg = runner.invoke(
        app,
        [
            "run",
            str(FIXTURES / "sample-skill-v2-regressed"),
            "--runner",
            "mock",
            "--baseline",
            "pinned",
            "--fail-on-regression",
            "--format",
            "json",
            "--storage-dir",
            str(sdir),
        ],
    )
    assert res_reg.exit_code == 1, res_reg.output
    reg_data = json.loads(res_reg.output)
    assert reg_data["diff"]["summary"]["regressions"] == 2
    v2_reg_id = reg_data["run"]["metadata"]["run_id"]

    # 4. v2-improved passes regression gate (exit code 0) with 1 improvement
    res_imp = runner.invoke(
        app,
        [
            "run",
            str(FIXTURES / "sample-skill-v2-improved"),
            "--runner",
            "mock",
            "--baseline",
            "pinned",
            "--fail-on-regression",
            "--min-pass-rate",
            "1.0",
            "--format",
            "json",
            "--storage-dir",
            str(sdir),
        ],
    )
    assert res_imp.exit_code == 0, res_imp.output
    imp_data = json.loads(res_imp.output)
    assert imp_data["diff"]["summary"]["regressions"] == 0
    assert imp_data["diff"]["summary"]["improved"] == 1
    assert imp_data["run"]["metadata"]["pass_rate"] == 1.0

    # 5. diff --format html --out
    html_file = tmp_path / "diff.html"
    res_html = runner.invoke(
        app,
        [
            "diff",
            v1_run_id,
            v2_reg_id,
            "--format",
            "html",
            "--out",
            str(html_file),
            "--storage-dir",
            str(sdir),
        ],
    )
    assert res_html.exit_code == 0, res_html.output
    content = html_file.read_text(encoding="utf-8")
    assert "<!DOCTYPE html>" in content
    assert "http://" not in content and "https://" not in content

    # 6. runs list
    res_runs = runner.invoke(app, ["runs", "list", "--storage-dir", str(sdir)])
    assert res_runs.exit_code == 0
    assert v1_run_id in res_runs.output
