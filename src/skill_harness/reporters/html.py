"""Self-contained static HTML side-by-side diff viewer (zero external CDN dependencies)."""

from __future__ import annotations

import difflib
import html

from skill_harness.differ import diff_runs
from skill_harness.models import (
    ABLiftReport,
    DiffReport,
    DiffStatus,
    PromptDiff,
    RunRecord,
    RunSummaryWithDiff,
)
from skill_harness.storage import RunStorage

_CSS = """
body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; margin: 24px; background: #0d1117; color: #e6edf3; }
h1, h2, h3 { color: #f0f6fc; }
.meta { color: #8b949e; margin-bottom: 16px; }
.cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 12px; margin: 16px 0 24px; }
.card { background: #161b22; border: 1px solid #30363d; border-radius: 8px; padding: 12px; }
.card .label { font-size: 12px; color: #8b949e; text-transform: uppercase; }
.card .value { font-size: 22px; font-weight: 700; margin-top: 4px; }
.filters { margin-bottom: 16px; display: flex; gap: 8px; flex-wrap: wrap; }
.btn { background: #21262d; color: #c9d1d9; border: 1px solid #30363d; border-radius: 6px; padding: 6px 12px; cursor: pointer; font-size: 13px; }
.btn.active { background: #1f6feb; color: #ffffff; border-color: #388bfd; }
.prompt-card { background: #161b22; border: 1px solid #30363d; border-radius: 8px; margin-bottom: 16px; overflow: hidden; }
.prompt-hdr { padding: 12px 16px; display: flex; justify-content: space-between; align-items: center; border-bottom: 1px solid #30363d; background: #1c2128; }
.badge { padding: 2px 8px; border-radius: 12px; font-size: 12px; font-weight: 600; }
.REGRESSION { background: #6e161d; color: #ffa198; }
.IMPROVED { background: #134a26; color: #7ee787; }
.STILL_FAILING { background: #5a420b; color: #f2cc60; }
.STILL_PASSING { background: #1f3328; color: #7ee787; }
.FLAKY_SHIFT { background: #4d2268; color: #d2a8ff; }
.ADDED, .REMOVED { background: #1f3856; color: #79c0ff; }
.flips { padding: 8px 16px; font-size: 13px; color: #d2a8ff; border-bottom: 1px solid #30363d; }
.sbs { width: 100%; border-collapse: collapse; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; table-layout: fixed; }
.sbs th { background: #161b22; color: #8b949e; padding: 6px 10px; text-align: left; border-bottom: 1px solid #30363d; }
.sbs td { padding: 2px 8px; vertical-align: top; white-space: pre-wrap; word-break: break-word; border-right: 1px solid #21262d; }
.sbs td.ln { width: 38px; color: #6e7681; text-align: right; user-select: none; }
.del { background: rgba(248, 81, 73, 0.18); }
.add { background: rgba(46, 160, 67, 0.18); }
.eq { background: transparent; }
details { margin: 12px 0; }
summary { cursor: pointer; font-weight: 600; padding: 8px 12px; background: #161b22; border: 1px solid #30363d; border-radius: 6px; }
"""

_JS = """
function filterStatus(status, btn) {
  document.querySelectorAll('.filters .btn').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
  document.querySelectorAll('.prompt-card').forEach(el => {
    if (status === 'ALL' || el.dataset.status === status) {
      el.style.display = 'block';
    } else {
      el.style.display = 'none';
    }
  });
}
"""


def _side_by_side_table(left_text: str, right_text: str, left_label: str, right_label: str) -> str:
    a_lines = left_text.splitlines()
    b_lines = right_text.splitlines()
    sm = difflib.SequenceMatcher(None, a_lines, b_lines)
    rows: list[str] = [
        "<table class='sbs'><thead><tr>"
        f"<th class='ln'>#</th><th>{html.escape(left_label)}</th>"
        f"<th class='ln'>#</th><th>{html.escape(right_label)}</th>"
        "</tr></thead><tbody>"
    ]
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        max_len = max(i2 - i1, j2 - j1)
        for offset in range(max_len):
            ai = i1 + offset
            bi = j1 + offset
            has_a = ai < i2
            has_b = bi < j2
            ln_a = str(ai + 1) if has_a else ""
            ln_b = str(bi + 1) if has_b else ""
            txt_a = html.escape(a_lines[ai]) if has_a else ""
            txt_b = html.escape(b_lines[bi]) if has_b else ""
            cls_a = "eq" if tag == "equal" else ("del" if has_a else "eq")
            cls_b = "eq" if tag == "equal" else ("add" if has_b else "eq")
            rows.append(
                f"<tr><td class='ln'>{ln_a}</td><td class='{cls_a}'>{txt_a}</td>"
                f"<td class='ln'>{ln_b}</td><td class='{cls_b}'>{txt_b}</td></tr>"
            )
    rows.append("</tbody></table>")
    return "".join(rows)


def _extract_sides_from_unified(unified: str) -> tuple[str, str]:
    if not unified:
        return "", ""
    left: list[str] = []
    right: list[str] = []
    # The first two lines name the files; a later "---" is a removed line of content.
    for line in unified.splitlines()[2:]:
        if line.startswith("@@"):
            continue
        if line.startswith("-"):
            left.append(line[1:])
        elif line.startswith("+"):
            right.append(line[1:])
        elif line.startswith(" "):
            left.append(line[1:])
            right.append(line[1:])
    return "\n".join(left), "\n".join(right)


def render_html(
    obj: DiffReport | RunRecord | ABLiftReport | RunSummaryWithDiff,
    storage: RunStorage | None = None,
) -> str:
    """Render a self-contained static HTML side-by-side diff viewer."""
    skill_a = ""
    skill_b = ""
    outputs_a: dict[str, str] = {}
    outputs_b: dict[str, str] = {}

    if isinstance(obj, RunSummaryWithDiff):
        if obj.diff is not None:
            diff = obj.diff
        else:
            diff = diff_runs(obj.run, obj.run, include_output_diffs=False)
        for r in obj.run.results:
            outputs_b[r.prompt_id] = r.output_text
    elif isinstance(obj, ABLiftReport):
        diff = obj.diff
        for r in obj.without_skill_run.results:
            outputs_a[r.prompt_id] = r.output_text
        for r in obj.with_skill_run.results:
            outputs_b[r.prompt_id] = r.output_text
    elif isinstance(obj, RunRecord):
        diff = diff_runs(obj, obj, include_output_diffs=False)
        for r in obj.results:
            outputs_a[r.prompt_id] = r.output_text
            outputs_b[r.prompt_id] = r.output_text
    else:
        diff = obj

    if storage is not None:
        try:
            ra = storage.load_run(diff.run_a)
            rb = storage.load_run(diff.run_b)
            skill_a = storage.load_skill_snapshot(diff.run_a)
            skill_b = storage.load_skill_snapshot(diff.run_b)
            outputs_a = {r.prompt_id: r.output_text for r in ra.results}
            outputs_b = {r.prompt_id: r.output_text for r in rb.results}
        except Exception:
            pass

    s = diff.summary
    cards = [
        ("Pass Rate A", f"{s.pass_rate_a:.1%}"),
        ("Pass Rate B", f"{s.pass_rate_b:.1%}"),
        ("Delta", f"{s.pass_rate_delta:+.1%}"),
        ("Regressions", str(s.regressions)),
        ("Improved", str(s.improved)),
        ("Still Failing", str(s.still_failing)),
        ("High Drift", str(s.high_drift_count)),
    ]
    cards_html = "".join(
        f"<div class='card'><div class='label'>{html.escape(lbl)}</div>"
        f"<div class='value'>{html.escape(val)}</div></div>"
        for lbl, val in cards
    )

    skill_section = ""
    if skill_a or skill_b:
        skill_section = (
            "<details open><summary>SKILL.md Side-by-Side Diff</summary>"
            + _side_by_side_table(skill_a, skill_b, f"{diff.run_a}/SKILL.md", f"{diff.run_b}/SKILL.md")
            + "</details>"
        )
    elif diff.skill_diff:
        sa, sb = _extract_sides_from_unified(diff.skill_diff)
        skill_section = (
            "<details open><summary>SKILL.md Changed Hunks</summary>"
            + _side_by_side_table(sa, sb, f"{diff.run_a}/SKILL.md", f"{diff.run_b}/SKILL.md")
            + "</details>"
        )

    prompt_blocks: list[str] = []
    for p in diff.prompts:
        left = outputs_a.get(p.prompt_id, "")
        right = outputs_b.get(p.prompt_id, "")
        if not left and not right and p.unified_output_diff:
            left, right = _extract_sides_from_unified(p.unified_output_diff)

        flips_html = ""
        if p.assertion_flips:
            flip_items = ", ".join(
                f"{html.escape(f.type)}: {f.before_passed} &rarr; {f.after_passed}"
                for f in p.assertion_flips
            )
            flips_html = f"<div class='flips'>Assertion flips: {flip_items}</div>"

        table_html = _side_by_side_table(
            left, right, f"Before ({diff.run_a})", f"After ({diff.run_b})"
        )
        drift_badge = " <span>[HIGH DRIFT]</span>" if p.high_drift else ""
        prompt_blocks.append(
            f"<div class='prompt-card' data-status='{html.escape(p.status.value)}'>"
            f"<div class='prompt-hdr'><div><strong>{html.escape(p.prompt_id)}</strong> "
            f"<span class='meta'>({html.escape(p.category or '')})</span></div>"
            f"<div>drift={p.drift_score:.2f}{drift_badge} "
            f"<span class='badge {html.escape(p.status.value)}'>{html.escape(p.status.value)}</span></div></div>"
            f"{flips_html}{table_html}</div>"
        )

    filter_buttons = "".join(
        f"<button class='btn{' active' if st == 'ALL' else ''}' onclick=\"filterStatus('{st}', this)\">{st}</button>"
        for st in ["ALL", *(st.value for st in DiffStatus)]
    )

    return (
        "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'/>"
        f"<title>skill-harness Diff: {html.escape(diff.skill_name)}</title>"
        f"<style>{_CSS}</style></head><body>"
        f"<h1>skill-harness Diff Viewer: {html.escape(diff.skill_name)}</h1>"
        f"<div class='meta'>Baseline: <code>{html.escape(diff.run_a)}</code> &rarr; "
        f"Candidate: <code>{html.escape(diff.run_b)}</code></div>"
        f"<div class='cards'>{cards_html}</div>"
        f"{skill_section}"
        f"<h2>Prompt Comparisons</h2><div class='filters'>{filter_buttons}</div>"
        f"{''.join(prompt_blocks)}"
        f"<script>{_JS}</script></body></html>"
    )
