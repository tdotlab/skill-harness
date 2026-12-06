"""Immutable snapshot storage, content-addressed caching, and named baselines."""

from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from skill_harness.models import (
    BaselineRecord,
    DiffReport,
    GoldenPrompt,
    RunMetadata,
    RunMode,
    RunRecord,
    SingleAttemptResult,
)

_SECRET_ENV_VARS = (
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "SKILL_HARNESS_API_KEY",
)


def redact_secrets(text: str) -> str:
    """Redact any active API key environment variable values from persisted text."""
    result = text
    for env_name in _SECRET_ENV_VARS:
        val = os.environ.get(env_name, "").strip()
        if len(val) >= 4 and val in result:
            result = result.replace(val, f"[REDACTED:{env_name}]")
    return result


def compute_cache_key(
    skill_sha256: str,
    prompt: GoldenPrompt,
    runner_id: str,
    model: str | None,
    mode: RunMode,
    run_index: int,
    include_refs: bool = False,
    refs_sha256: str = "",
) -> str:
    """Compute a deterministic SHA-256 content-addressed cache key."""
    payload = {
        "skill_sha256": skill_sha256 if mode != RunMode.without_skill else "NO_SKILL",
        "include_refs": include_refs if mode != RunMode.without_skill else False,
        "refs_sha256": refs_sha256 if (include_refs and mode != RunMode.without_skill) else "",
        "prompt": prompt.model_dump(mode="json"),
        "runner": runner_id,
        "model": model or "",
        "mode": mode.value,
        "run_index": run_index,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def generate_run_id(skill_sha256: str, suite_sha256: str, mode: RunMode) -> str:
    """Generate a unique timestamped run_id: <YYYYMMDDTHHMMSSZ>_<short_hash>."""
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    entropy = f"{ts}:{skill_sha256}:{suite_sha256}:{mode.value}:{uuid.uuid4().hex}"
    short_hash = hashlib.sha256(entropy.encode("utf-8")).hexdigest()[:8]
    return f"{ts}_{short_hash}"


def _safe_filename(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", name)


class RunStorage:
    """Filesystem storage under .skill-harness/ for runs, baselines, and cache."""

    def __init__(self, root_dir: Path | str | None = None) -> None:
        if root_dir is None:
            env_dir = os.environ.get("SKILL_HARNESS_DIR")
            self.root_dir = Path(env_dir) if env_dir else Path(".skill-harness")
        else:
            self.root_dir = Path(root_dir)
        self.runs_dir = self.root_dir / "runs"
        self.baselines_dir = self.root_dir / "baselines"
        self.cache_dir = self.root_dir / "cache"

    def _ensure_dirs(self) -> None:
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self.baselines_dir.mkdir(parents=True, exist_ok=True)
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def _validate_run_id(self, run_id: str) -> Path:
        if not run_id or "/" in run_id or "\\" in run_id or ".." in run_id:
            raise ValueError(f"Invalid run_id: {run_id}")
        run_dir = self.runs_dir / run_id
        if not run_dir.is_dir():
            raise FileNotFoundError(f"Run '{run_id}' not found in {self.runs_dir}")
        return run_dir

    def save_run(self, run: RunRecord, skill_raw_content: str) -> Path:
        """Persist an immutable run snapshot to .skill-harness/runs/<run_id>/."""
        self._ensure_dirs()
        run_dir = self.runs_dir / run.metadata.run_id
        outputs_dir = run_dir / "outputs"
        outputs_dir.mkdir(parents=True, exist_ok=True)

        # Redact any accidental secret leakage before writing to disk
        serialized_run = redact_secrets(run.model_dump_json(indent=2))
        (run_dir / "run.json").write_text(serialized_run, encoding="utf-8")
        (run_dir / "skill_snapshot.md").write_text(redact_secrets(skill_raw_content), encoding="utf-8")

        for result in run.results:
            safe_pid = _safe_filename(result.prompt_id)
            (outputs_dir / f"{safe_pid}.txt").write_text(
                redact_secrets(result.output_text), encoding="utf-8"
            )
            if result.tool_calls:
                tools_json = json.dumps(
                    [tc.model_dump(mode="json") for tc in result.tool_calls], indent=2
                )
                (outputs_dir / f"{safe_pid}.tools.json").write_text(
                    redact_secrets(tools_json), encoding="utf-8"
                )

        return run_dir

    def load_run(self, run_id: str) -> RunRecord:
        """Load a saved RunRecord by run_id."""
        run_dir = self._validate_run_id(run_id)
        run_file = run_dir / "run.json"
        if not run_file.is_file():
            raise FileNotFoundError(f"run.json missing in {run_dir}")
        return RunRecord.model_validate_json(run_file.read_text(encoding="utf-8"))

    def load_skill_snapshot(self, run_id: str) -> str:
        """Load the exact SKILL.md snapshot archived for run_id."""
        run_dir = self._validate_run_id(run_id)
        snap = run_dir / "skill_snapshot.md"
        if not snap.is_file():
            return ""
        return snap.read_text(encoding="utf-8")

    def list_runs(self, skill_name: str | None = None, limit: int = 20) -> list[RunMetadata]:
        """List runs newest-first, optionally filtered by skill_name."""
        if not self.runs_dir.is_dir():
            return []
        entries: list[tuple[str, float, RunMetadata]] = []
        for child in self.runs_dir.iterdir():
            run_file = child / "run.json"
            if not child.is_dir() or not run_file.is_file():
                continue
            try:
                record = RunRecord.model_validate_json(run_file.read_text(encoding="utf-8"))
            except Exception:
                continue
            if skill_name and record.metadata.skill_name != skill_name:
                continue
            entries.append((record.metadata.timestamp, run_file.stat().st_mtime, record.metadata))

        entries.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return [item[2] for item in entries[:limit]]

    def get_latest_run(
        self, skill_name: str | None = None, exclude_run_id: str | None = None
    ) -> RunRecord | None:
        """Return the most recent RunRecord matching criteria."""
        metas = self.list_runs(skill_name=skill_name, limit=100)
        for meta in metas:
            if exclude_run_id and meta.run_id == exclude_run_id:
                continue
            return self.load_run(meta.run_id)
        return None

    def _baseline_file(self, skill_name: str) -> Path:
        return self.baselines_dir / f"{_safe_filename(skill_name)}.json"

    def _read_skill_baselines(self, skill_name: str) -> dict[str, BaselineRecord]:
        path = self._baseline_file(skill_name)
        if not path.is_file():
            return {}
        raw = json.loads(path.read_text(encoding="utf-8"))
        return {k: BaselineRecord.model_validate(v) for k, v in raw.items()}

    def set_baseline(self, run_id: str, baseline_name: str = "default") -> BaselineRecord:
        """Pin a run_id as a named baseline for its skill."""
        self._ensure_dirs()
        run = self.load_run(run_id)
        meta = run.metadata
        record = BaselineRecord(
            skill_name=meta.skill_name,
            baseline_name=baseline_name,
            run_id=meta.run_id,
            skill_sha256=meta.skill_sha256,
            suite_sha256=meta.suite_sha256,
            pass_rate=meta.pass_rate,
        )
        existing = self._read_skill_baselines(meta.skill_name)
        existing[baseline_name] = record
        serialized = json.dumps(
            {k: v.model_dump(mode="json") for k, v in existing.items()}, indent=2
        )
        self._baseline_file(meta.skill_name).write_text(serialized, encoding="utf-8")
        return record

    def get_baseline(self, skill_name: str, baseline_name: str = "default") -> BaselineRecord | None:
        """Retrieve a named baseline for skill_name."""
        return self._read_skill_baselines(skill_name).get(baseline_name)

    def list_baselines(self, skill_name: str | None = None) -> list[BaselineRecord]:
        """List all saved baselines, optionally filtered by skill_name."""
        if not self.baselines_dir.is_dir():
            return []
        records: list[BaselineRecord] = []
        for path in sorted(self.baselines_dir.glob("*.json")):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            for val in raw.values():
                rec = BaselineRecord.model_validate(val)
                if skill_name and rec.skill_name != skill_name:
                    continue
                records.append(rec)
        return records

    def resolve_baseline_run_id(
        self,
        baseline_spec: str,
        skill_name: str,
        exclude_run_id: str | None = None,
    ) -> str | None:
        """Resolve 'none', 'pinned', 'latest', named baseline, or explicit run_id."""
        spec = baseline_spec.strip()
        if not spec or spec.lower() == "none":
            return None
        if spec.lower() in ("pinned", "default"):
            rec = self.get_baseline(skill_name, "default")
            return rec.run_id if rec else None
        if spec.lower() == "latest":
            latest = self.get_latest_run(skill_name=skill_name, exclude_run_id=exclude_run_id)
            return latest.metadata.run_id if latest else None

        named = self.get_baseline(skill_name, spec)
        if named is not None:
            return named.run_id

        # Treat as explicit run_id
        self._validate_run_id(spec)
        return spec

    def get_cached_attempt(self, cache_key: str) -> SingleAttemptResult | None:
        """Return a cached SingleAttemptResult if present."""
        cache_file = self.cache_dir / f"{cache_key}.json"
        if not cache_file.is_file():
            return None
        try:
            attempt = SingleAttemptResult.model_validate_json(cache_file.read_text(encoding="utf-8"))
            attempt.cached = True
            return attempt
        except Exception:
            return None

    def save_cached_attempt(self, cache_key: str, attempt: SingleAttemptResult) -> None:
        """Store a SingleAttemptResult under its content-addressed key."""
        self._ensure_dirs()
        cache_file = self.cache_dir / f"{cache_key}.json"
        to_store = attempt.model_copy(update={"cached": False, "cache_key": cache_key})
        cache_file.write_text(redact_secrets(to_store.model_dump_json(indent=2)), encoding="utf-8")

    def save_latest_diff(self, diff: DiffReport) -> None:
        """Persist the latest DiffReport JSON for quick inspection / MCP resource."""
        self._ensure_dirs()
        (self.root_dir / "latest_diff.json").write_text(
            redact_secrets(diff.model_dump_json(indent=2)), encoding="utf-8"
        )

    def load_latest_diff(self) -> DiffReport | None:
        """Load the most recent DiffReport if available."""
        path = self.root_dir / "latest_diff.json"
        if not path.is_file():
            return None
        try:
            return DiffReport.model_validate_json(path.read_text(encoding="utf-8"))
        except Exception:
            return None
