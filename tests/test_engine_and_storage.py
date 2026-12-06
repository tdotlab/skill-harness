"""Tests for EvalEngine, RunStorage caching/baselines/redaction, and all 4 reporters."""

from __future__ import annotations

from pathlib import Path

from skill_harness.differ import diff_runs
from skill_harness.engine import EvalEngine
from skill_harness.models import RunMode
from skill_harness.reporters import render_html, render_json, render_markdown, render_terminal
from skill_harness.runners.mock_runner import MockRunner
from skill_harness.storage import RunStorage

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def test_engine_caching_and_no_cache(tmp_path: Path) -> None:
    storage = RunStorage(tmp_path / ".skill-harness")
    calls = 0

    def counting_responder(sys_p: str, usr_p: str, cfg):
        nonlocal calls
        calls += 1
        return MockRunner().run(sys_p, usr_p, cfg)

    runner = MockRunner(responder=counting_responder)
    engine = EvalEngine(runner=runner, storage=storage)

    r1 = engine.run_suite(FIXTURES / "sample-skill-v1", mode=RunMode.with_skill, use_cache=True)
    assert calls == 10
    assert r1.metadata.passed_prompts == 9
    assert all(res.cached_hits == 0 for res in r1.results)

    # Second run hits cache (0 runner calls)
    r2 = engine.run_suite(FIXTURES / "sample-skill-v1", mode=RunMode.with_skill, use_cache=True)
    assert calls == 10
    assert all(res.cached_hits == 1 for res in r2.results)

    # --no-cache forces re-execution
    r3 = engine.run_suite(FIXTURES / "sample-skill-v1", mode=RunMode.with_skill, use_cache=False)
    assert calls == 20
    assert all(res.cached_hits == 0 for res in r3.results)


def test_flake_detection_multi_run(tmp_path: Path) -> None:
    from skill_harness.models import RunnerOutput

    storage = RunStorage(tmp_path / ".skill-harness")
    passing_out = RunnerOutput(
        text=(
            "## Risk Assessment\n"
            "Reviewed the migration SQL carefully for locking and table rewrite risks before deploy.\n\n"
            "## Rollback Plan\n"
            "Prepare and verify a reversible down-migration script or snapshot restore point."
        ),
        skill_triggered=True,
    )
    failing_out = RunnerOutput(text="Short incomplete answer", skill_triggered=True)
    # Script gp-01 to pass on run 0, fail on run 1, pass on run 2
    runner = MockRunner(
        responses={
            "gp-01-happy-alter-table": [
                passing_out,
                failing_out,
                passing_out,
            ]
        }
    )
    engine = EvalEngine(runner=runner, storage=storage)
    rec = engine.run_suite(
        FIXTURES / "sample-skill-v1",
        prompt_ids=["gp-01-happy-alter-table"],
        runs=3,
        use_cache=False,
    )
    p = rec.results[0]
    assert p.total_runs == 3
    assert p.pass_count == 2
    assert p.flaky is True
    assert p.passed is False
    assert rec.metadata.flaky_prompts == 1


def test_ab_mode_storage_snapshots_and_secret_redaction(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-super-secret-value-12345")
    storage = RunStorage(tmp_path / ".skill-harness")
    runner = MockRunner(
        responses={
            "gp-02-happy-drop-column": "## Risk Assessment\nHIGH risk leak sk-super-secret-value-12345"
        }
    )
    engine = EvalEngine(runner=runner, storage=storage)
    ab = engine.run_ab(FIXTURES / "sample-skill-v1", use_cache=False)

    assert ab.lift_pass_rate > 0
    assert len(ab.improved_prompts) >= 7
    assert ab.regressed_prompts == []

    run_dir = storage.runs_dir / ab.with_skill_run.metadata.run_id
    assert (run_dir / "run.json").is_file()
    assert (run_dir / "skill_snapshot.md").is_file()
    assert (run_dir / "outputs" / "gp-02-happy-drop-column.txt").is_file()

    # Secret value must never appear in persisted files
    saved_txt = (run_dir / "outputs" / "gp-02-happy-drop-column.txt").read_text(encoding="utf-8")
    saved_json = (run_dir / "run.json").read_text(encoding="utf-8")
    assert "sk-super-secret-value-12345" not in saved_txt
    assert "sk-super-secret-value-12345" not in saved_json
    assert "[REDACTED:OPENAI_API_KEY]" in saved_txt

    # Named baseline resolution
    storage.set_baseline(ab.with_skill_run.metadata.run_id, "default")
    assert storage.resolve_baseline_run_id("pinned", "safe-migration-reviewer") == ab.with_skill_run.metadata.run_id


def test_all_four_reporters_and_self_contained_html(tmp_path: Path) -> None:
    storage = RunStorage(tmp_path / ".skill-harness")
    engine = EvalEngine(runner=MockRunner(), storage=storage)
    r_v1 = engine.run_suite(FIXTURES / "sample-skill-v1")
    r_v2 = engine.run_suite(FIXTURES / "sample-skill-v2-regressed")

    diff = diff_runs(
        r_v1,
        r_v2,
        skill_a=storage.load_skill_snapshot(r_v1.metadata.run_id),
        skill_b=storage.load_skill_snapshot(r_v2.metadata.run_id),
    )
    assert diff.summary.regressions == 2

    term_out = render_terminal(diff)
    assert "REGRESSION" in term_out

    json_out = render_json(diff)
    assert '"regressions": 2' in json_out

    md_out = render_markdown(diff)
    assert "REGRESSION" in md_out
    assert "<details>" in md_out

    html_out = render_html(diff, storage=storage)
    assert "<!DOCTYPE html>" in html_out
    assert "gp-01-happy-alter-table" in html_out
    assert "http://" not in html_out
    assert "https://" not in html_out
