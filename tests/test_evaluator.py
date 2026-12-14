"""Tests for the deterministic draft-quality evaluator."""

import json
from pathlib import Path

from postmortem_copilot.cli import main
from postmortem_copilot.evaluator import (
    action_item_problems,
    evaluate,
    extract_numeric_claims,
    parse_action_items,
    split_sections,
)
from postmortem_copilot.timeline import load_timeline

EXAMPLES = Path(__file__).parent.parent / "examples"

GOOD = (EXAMPLES / "sample-postmortem.md").read_text(encoding="utf-8")

BAD = """## Summary
The careless operator caused a 3h outage affecting 9000 users. It was
human error and they should have known better.

## Impact
Everyone was affected.

## Root Cause Analysis
The operator deployed the wrong config. This definitely caused everything.

## Action Items

| Action | Owner | Priority | Type |
|---|---|---|---|
| Be more careful | | high | Other |
| Improve monitoring | on-call | P9 | Detect |
"""


def sample_events():
    return load_timeline(str(EXAMPLES / "sample-timeline.json"))


def test_sample_draft_scores_100_against_sample_timeline():
    report = evaluate(GOOD, events=sample_events())
    assert report.score == 100
    assert all(c.status == "pass" for c in report.checks)


def test_bad_draft_scores_low_with_named_failures():
    report = evaluate(BAD, events=sample_events())
    assert report.score < 40
    by_name = {c.name: c for c in report.checks}
    assert by_name["structure"].status == "warn"  # 4 of 8 sections
    assert by_name["blameless_language"].status == "fail"
    assert by_name["action_items"].status == "fail"
    assert "3h" in report.metrics["unsupported_numeric_claims"]
    assert "9000users" in report.metrics["unsupported_numeric_claims"]


def test_numeric_claims_normalise_units():
    claims = extract_numeric_claims("down 27 minutes, p99 400 ms, 98% hit, 5m window")
    assert claims == ["27min", "400ms", "98%", "5min"]


def test_bare_numbers_are_not_claims():
    assert extract_numeric_claims("P0, 5 whys, section 3, v2.14.3") == []


def test_action_item_thresholds_are_not_grounding_claims():
    # Forward-looking thresholds in Action Items are proposals, not claims
    # about the incident, so they must not count as unsupported.
    report = evaluate(GOOD, events=sample_events())
    assert "60s" not in report.metrics["numeric_claims"]
    assert "80%" not in report.metrics["numeric_claims"]


def test_no_timeline_skips_grounding_and_coverage_and_rescales():
    report = evaluate(GOOD)
    names = [c.name for c in report.checks]
    assert "numeric_grounding" not in names
    assert "timeline_coverage" not in names
    assert report.score == 100


def test_missing_sections_named():
    report = evaluate("## Summary\nOnly this.\n")
    structure = report.checks[0]
    assert "Impact" in structure.detail
    assert "Lessons Learned" in structure.detail


def test_uncertainty_marks_counted():
    report = evaluate(GOOD, events=sample_events())
    assert report.metrics["inferred_marks"] >= 1
    assert report.metrics["unknown_marks"] >= 1


def test_parse_action_items_skips_header_and_separator():
    items = parse_action_items(split_sections(GOOD)["Action Items"])
    assert len(items) == 3
    assert items[0]["priority"] == "P1"
    assert items[0]["type"] == "Prevent"


def test_action_item_problems():
    vague = {"action": "Improve monitoring", "owner": "", "priority": "high", "type": "Other"}
    problems = action_item_problems(vague)
    assert any("vague" in p for p in problems)
    assert "no owner" in problems
    good = {"action": "Add TTL guardrail", "owner": "release eng", "priority": "P1", "type": "Prevent"}
    assert action_item_problems(good) == []


def test_reference_comparison_reported_not_scored():
    with_ref = evaluate(GOOD, events=sample_events(), reference_markdown=BAD)
    without = evaluate(GOOD, events=sample_events())
    assert with_ref.score == without.score
    assert with_ref.reference["reference_action_items"] == 2
    assert with_ref.reference["draft_action_items"] == 3


def test_report_serialises_to_dict():
    data = evaluate(GOOD, events=sample_events()).to_dict()
    json.dumps(data)  # must be JSON-safe
    assert data["score"] == 100


def test_cli_eval_text_and_min_score(tmp_path, capsys):
    draft = tmp_path / "draft.md"
    draft.write_text(GOOD, encoding="utf-8")
    rc = main(
        [
            "eval",
            str(draft),
            "--timeline",
            str(EXAMPLES / "sample-timeline.json"),
            "--min-score",
            "90",
        ]
    )
    assert rc == 0
    assert "100/100" in capsys.readouterr().out


def test_cli_eval_min_score_gate_fails_bad_draft(tmp_path, capsys):
    draft = tmp_path / "bad.md"
    draft.write_text(BAD, encoding="utf-8")
    rc = main(["eval", str(draft), "--min-score", "90"])
    assert rc == 1


def test_cli_eval_missing_file_returns_1(capsys):
    assert main(["eval", "/nonexistent/draft.md"]) == 1
    assert "Error" in capsys.readouterr().err
