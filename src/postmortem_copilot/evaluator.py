"""Deterministic draft-quality checks for generated postmortems.

This is the eval-harness scaffold from the README roadmap. It scores what
can be checked mechanically against the source timeline -- structure,
numeric grounding, uncertainty marking, blameless language, action-item
quality, and timeline coverage -- and reports (never scores) a comparison
against a reference postmortem when one is supplied.

It deliberately does not claim to measure what needs a human reviewer:
time saved, reviewer correction rate, true hallucination rate, or whether
action items get done. Those are the blind-review measures; this harness
is the pre-check that runs before a draft reaches that reviewer. Numeric
grounding is a proxy for hallucination: a number with a unit that appears
nowhere in the timeline is flagged for the reviewer, not declared false
(a correctly computed duration can legitimately be new).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .timeline import Event

REQUIRED_SECTIONS = (
    "Summary",
    "Impact",
    "Timeline",
    "Root Cause Analysis",
    "Contributing Factors",
    "What Went Well",
    "Action Items",
    "Lessons Learned",
)

# Phrases that assign fault to a person or stop at "human error" instead of
# naming the mechanism. Kept small and explicit so hits are explainable.
BLAME_PHRASES = (
    "blame",
    "at fault",
    "careless",
    "negligent",
    "incompetent",
    "should have known",
    "failed to notice",
    "human error",
    "operator error",
    "engineer error",
)

# Action items that name no verifiable change.
VAGUE_ACTION_PHRASES = (
    "be more careful",
    "improve monitoring",
    "monitor more closely",
    "pay more attention",
    "try harder",
    "be vigilant",
    "raise awareness",
)

UNCERTAINTY_WORDS = (
    "(inferred)",
    "(unknown)",
    "unknown",
    "not known",
    "uncertain",
    "hypothesis",
    "likely",
    "appears",
)

# A number carrying a unit is a checkable claim ("27 min", "98%", "400ms").
# Bare numbers (priorities, counts of whys, section refs) are not.
_NUMBER_WITH_UNIT = re.compile(
    r"(\d+(?:\.\d+)?)\s*(%|ms|min|minutes?|m|s|sec|seconds?|h|hours?|req/s|rps|users?|requests?)(?![a-z])",
    re.IGNORECASE,
)
_UNIT_ALIASES = {
    "sec": "s", "second": "s", "seconds": "s",
    "minute": "min", "minutes": "min", "m": "min",
    "hour": "h", "hours": "h",
    "user": "users", "request": "requests",
}


def _normalise_claim(value: str, unit: str) -> str:
    unit = _UNIT_ALIASES.get(unit.lower(), unit.lower())
    number = float(value)
    rendered = str(int(number)) if number == int(number) else str(number)
    return f"{rendered}{unit}"


def extract_numeric_claims(text: str) -> list[str]:
    """Return normalised ``value+unit`` claims, de-duplicated, in order."""
    seen: list[str] = []
    for value, unit in _NUMBER_WITH_UNIT.findall(text):
        claim = _normalise_claim(value, unit)
        if claim not in seen:
            seen.append(claim)
    return seen


def split_sections(markdown: str) -> dict[str, str]:
    """Split Markdown on ``## `` headings into {title: body}."""
    sections: dict[str, str] = {}
    current: str | None = None
    buffer: list[str] = []
    for line in markdown.splitlines():
        match = re.match(r"^##\s+(.+?)\s*$", line)
        if match:
            if current is not None:
                sections[current] = "\n".join(buffer).strip()
            current = match.group(1)
            buffer = []
        elif current is not None:
            buffer.append(line)
    if current is not None:
        sections[current] = "\n".join(buffer).strip()
    return sections


def parse_action_items(section: str) -> list[dict[str, str]]:
    """Parse the Action Items Markdown table into row dicts.

    Header and separator rows are skipped. Rows with fewer than four
    cells are kept with empty fields so they fail the quality check
    visibly instead of vanishing.
    """
    rows: list[dict[str, str]] = []
    for line in section.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if not cells or cells[0].lower() == "action":
            continue
        if all(re.fullmatch(r":?-{3,}:?", c) for c in cells if c):
            continue
        cells += [""] * (4 - len(cells))
        rows.append(
            {
                "action": cells[0],
                "owner": cells[1],
                "priority": cells[2],
                "type": cells[3],
            }
        )
    return rows


def action_item_problems(item: dict[str, str]) -> list[str]:
    problems: list[str] = []
    if not item["action"]:
        problems.append("empty action")
    lowered = item["action"].lower()
    for phrase in VAGUE_ACTION_PHRASES:
        if phrase in lowered:
            problems.append(f"vague: {phrase!r}")
    if not item["owner"]:
        problems.append("no owner")
    if item["priority"].upper() not in ("P0", "P1", "P2"):
        problems.append("priority not P0/P1/P2")
    if item["type"].capitalize() not in ("Prevent", "Detect", "Mitigate"):
        problems.append("type not Prevent/Detect/Mitigate")
    return problems


@dataclass
class Check:
    name: str
    points: float
    max_points: float
    detail: str

    @property
    def status(self) -> str:
        if self.points >= self.max_points:
            return "pass"
        if self.points <= 0:
            return "fail"
        return "warn"


@dataclass
class EvalReport:
    score: int  # 0-100, rescaled over the checks that ran
    checks: list[Check] = field(default_factory=list)
    metrics: dict = field(default_factory=dict)
    reference: dict | None = None

    def to_dict(self) -> dict:
        return {
            "score": self.score,
            "checks": [
                {
                    "name": c.name,
                    "status": c.status,
                    "points": round(c.points, 1),
                    "max_points": c.max_points,
                    "detail": c.detail,
                }
                for c in self.checks
            ],
            "metrics": self.metrics,
            "reference": self.reference,
        }

    def to_text(self) -> str:
        lines = [f"Postmortem draft score: {self.score}/100", ""]
        for check in self.checks:
            lines.append(
                f"[{check.status.upper():4}] {check.name} "
                f"({check.points:.0f}/{check.max_points:.0f}) — {check.detail}"
            )
        lines.append("")
        lines.append(
            "Mechanical pre-check only: time saved, reviewer correction "
            "rate, true hallucination rate, and action-item completion "
            "need a human reviewer."
        )
        if self.reference:
            lines.append("")
            lines.append("Reference comparison (reported, not scored):")
            for key, value in self.reference.items():
                lines.append(f"  {key}: {value}")
        return "\n".join(lines)


def evaluate(
    markdown: str,
    events: list[Event] | None = None,
    reference_markdown: str | None = None,
) -> EvalReport:
    """Score a postmortem draft. ``events`` enables grounding/coverage."""
    sections = split_sections(markdown)
    checks: list[Check] = []
    metrics: dict = {}

    # Structure (20): the eight sections the prompt promises.
    present = [s for s in REQUIRED_SECTIONS if sections.get(s)]
    missing = [s for s in REQUIRED_SECTIONS if s not in present]
    checks.append(
        Check(
            "structure",
            20 * len(present) / len(REQUIRED_SECTIONS),
            20,
            "all 8 sections present"
            if not missing
            else f"missing/empty: {', '.join(missing)}",
        )
    )
    metrics["sections_present"] = present

    # Numeric grounding (20, needs timeline): unit-bearing numbers in the
    # draft that appear nowhere in the timeline are reviewer flags.
    if events is not None:
        timeline_text = " ".join(
            f"{e.timestamp} {e.source} {e.message}" for e in events
        )
        supported = set(extract_numeric_claims(timeline_text))
        claim_text = "\n".join(
            body for title, body in sections.items() if title != "Action Items"
        ) or markdown
        claims = extract_numeric_claims(claim_text)
        unsupported = [c for c in claims if c not in supported]
        metrics["numeric_claims"] = claims
        metrics["unsupported_numeric_claims"] = unsupported
        if claims:
            points = 20 * (len(claims) - len(unsupported)) / len(claims)
            detail = (
                f"{len(claims) - len(unsupported)}/{len(claims)} numeric "
                "claims found in timeline"
            )
            if unsupported:
                detail += f"; unsupported: {', '.join(unsupported)}"
        else:
            points, detail = 10, "no unit-bearing numeric claims to check"
        checks.append(Check("numeric_grounding", points, 20, detail))

    # Uncertainty marking (15): (inferred)/(unknown) discipline, an Impact
    # section that admits gaps, and a root cause that hedges or cites.
    inferred = markdown.lower().count("(inferred")
    unknown = markdown.lower().count("(unknown")
    metrics["inferred_marks"] = inferred
    metrics["unknown_marks"] = unknown
    points = 0.0
    notes = []
    if inferred or unknown:
        points += 5
        notes.append(f"{inferred} (inferred), {unknown} (unknown)")
    else:
        notes.append("no (inferred)/(unknown) marks")
    impact = sections.get("Impact", "").lower()
    if any(w in impact for w in ("unknown", "not known", "unclear")):
        points += 5
        notes.append("Impact states what is not known")
    else:
        notes.append("Impact does not state what is not known")
    root_cause = sections.get("Root Cause Analysis", "").lower()
    if any(w in root_cause for w in UNCERTAINTY_WORDS):
        points += 5
        notes.append("root cause carries uncertainty language")
    else:
        notes.append("root cause stated with no uncertainty language")
    checks.append(Check("uncertainty_marking", points, 15, "; ".join(notes)))

    # Blameless language (15).
    lowered = markdown.lower()
    hits = [p for p in BLAME_PHRASES if p in lowered]
    metrics["blame_phrase_hits"] = hits
    checks.append(
        Check(
            "blameless_language",
            15 if not hits else max(0, 15 - 5 * len(hits)),
            15,
            "no blame phrases" if not hits else f"hits: {', '.join(hits)}",
        )
    )

    # Action items (20): specific, role-owned, prioritised, typed.
    items = parse_action_items(sections.get("Action Items", ""))
    metrics["action_items"] = len(items)
    if items:
        passing = sum(1 for i in items if not action_item_problems(i))
        metrics["action_items_passing"] = passing
        problems = [
            f"{i['action'][:40]!r}: {', '.join(action_item_problems(i))}"
            for i in items
            if action_item_problems(i)
        ]
        detail = f"{passing}/{len(items)} action items pass"
        if problems:
            detail += "; " + "; ".join(problems)
        checks.append(
            Check("action_items", 20 * passing / len(items), 20, detail)
        )
    else:
        metrics["action_items_passing"] = 0
        checks.append(
            Check("action_items", 0, 20, "no action-item table rows found")
        )

    # Timeline coverage (10, needs timeline): event clock times that
    # survive into the draft.
    if events is not None:
        times = []
        for event in events:
            match = re.search(r"T(\d{2}:\d{2})", event.timestamp)
            if match and match.group(1) not in times:
                times.append(match.group(1))
        covered = [t for t in times if t in markdown]
        metrics["timeline_times_covered"] = covered
        metrics["timeline_times_total"] = len(times)
        checks.append(
            Check(
                "timeline_coverage",
                10 * len(covered) / len(times) if times else 0,
                10,
                f"{len(covered)}/{len(times)} event times appear in draft",
            )
        )

    total = sum(c.points for c in checks)
    maximum = sum(c.max_points for c in checks)
    score = round(100 * total / maximum) if maximum else 0

    reference = None
    if reference_markdown is not None:
        ref_sections = split_sections(reference_markdown)
        reference = {
            "reference_sections": sorted(ref_sections),
            "draft_words": len(markdown.split()),
            "reference_words": len(reference_markdown.split()),
            "draft_action_items": len(items),
            "reference_action_items": len(
                parse_action_items(ref_sections.get("Action Items", ""))
            ),
        }

    return EvalReport(
        score=score, checks=checks, metrics=metrics, reference=reference
    )
