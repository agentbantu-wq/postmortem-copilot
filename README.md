# postmortem-copilot

Turn incident timelines into blameless postmortem drafts with an LLM.

`pmc` takes a JSON timeline of incident events — alerts, deploys, on-call
notes — and produces a structured postmortem: summary, impact, timeline,
root-cause analysis, contributing factors, what went well, action items,
and lessons learned. Zero dependencies, works with any OpenAI-compatible
API (OpenAI, Azure, Ollama, vLLM, LiteLLM...).

## Why this exists

Incident platforms (incident.io, Rootly, FireHydrant) bundle AI
postmortems with the platform — and your incident data. postmortem-copilot
is the standalone alternative: bring any timeline export, point it at any
OpenAI-compatible model (including a local Ollama/vLLM instance your data
never leaves), and get a blameless draft in seconds. No platform lock-in,
no data leaving your VPC.

## Quickstart

```bash
git clone https://github.com/agentbantu-wq/postmortem-copilot
cd postmortem-copilot
pip install -e .
export OPENAI_API_KEY=sk-...

# create a sample timeline to see the format
pmc init

# generate a postmortem draft
pmc generate timeline.json --service checkout-api --severity SEV-2 -o postmortem.md
```

Using a local model:

```bash
export OPENAI_BASE_URL=http://localhost:11434/v1
export OPENAI_API_KEY=ollama
export POSTMORTEM_MODEL=llama3.1
pmc generate timeline.json
```

## Timeline format

A JSON array of events (or an object with an `"events"` key). Each event
needs `timestamp`, `source`, and `message`:

```json
{
  "events": [
    {"timestamp": "2026-09-18T14:02:11Z", "source": "alertmanager", "message": "Firing: CheckoutLatencyHigh"},
    {"timestamp": "2026-09-18T14:19:05Z", "source": "oncall", "message": "Rolled back to v2.14.2."}
  ]
}
```

Events are sorted chronologically automatically. Sources can be anything:
`alertmanager`, `deploy-bot`, `oncall`, `comms`, `slack`, ...

## Importing from Slack

Incident timelines usually live in a Slack channel, not a JSON file. `pmc
import` converts a Slack channel export (the JSON array Slack's export
tool writes, one file per channel per day) into a timeline:

```bash
pmc import slack inc-checkout-2026-09-18.json -o timeline.json
pmc generate timeline.json --service checkout-api --severity SEV-2
```

- Epoch timestamps (`ts`) become ISO-8601 UTC; messages are sorted
  chronologically.
- The author becomes the source: `slack:oncall`,
  `slack:deploy-bot`. Bot posts are kept — deploy and alert bots are often
  the most reliable signal in an incident channel.
- Channel housekeeping (joins, leaves, topic changes) and empty messages
  are skipped, and the import reports how many it dropped. Message text is
  kept verbatim, including `<@U...>` mentions.
- Alert bots that post with empty `text` and the content in an attachment
  are handled via the attachment's `fallback` text.

Try it with the bundled example (the same fictional incident as the
sample timeline):

```bash
pmc import slack examples/sample-slack-export.json -o timeline.json
```

## Importing from PagerDuty

If your team pages through PagerDuty, the incident's own log is the
timeline. Export it from the PagerDuty REST API — `GET
/incidents/{id}/log_entries` — and hand the JSON to `pmc import`:

```bash
# https://api.pagerduty.com/incidents/Q1A2B3C4D5E6F7/log_entries
#   -H "Authorization: Token token=$PAGERDUTY_TOKEN" \
#   -H "Accept: application/vnd.pagerduty+json;version=2" > pd-incident.json
pmc import pagerduty pd-incident.json -o timeline.json
pmc generate timeline.json --service checkout-api --severity SEV-2
```

- Each log entry becomes one event, sorted chronologically. The entry's
  own `summary` is kept verbatim ("Incident acknowledged by Shiva S");
  annotation and status-update notes are used when there is no summary.
- The agent becomes the source: `pagerduty:Shiva S`. Entries with no
  agent are attributed to `pagerduty:system`.
- Paging noise is skipped: `notify_log_entry` entries (one per SMS / phone
  / email / push attempt) are dropped, and the import reports how many
  entries it skipped.
- If you also include the incident object (`GET /incidents/{id}`) under an
  `"incident"` key, one header event is added — "Incident #142 triggered:
  CheckoutLatencyHigh … (service: checkout-api, urgency: high)" — and the
  trigger log entry at the same second is deduplicated against it.

Try it with the bundled example (the same fictional incident as the
sample timeline):

```bash
pmc import pagerduty examples/sample-pagerduty-export.json -o timeline.json
```

## Importing from incident.io

If your team runs incidents in incident.io, its curated timeline is the
narrative of the incident. Export it from the incident.io API — `GET
/v2/incident_timeline_items?incident_id=...` — and hand the JSON to
`pmc import`:

```bash
# https://api.incident.io/v2/incident_timeline_items?incident_id=01J8X1A2B3C4D5E6F7G8H9J0K
#   -H "Authorization: Bearer <redacted>" > io-incident.json
pmc import incidentio io-incident.json -o timeline.json
pmc generate timeline.json --service checkout-api --severity SEV-2
```

- Each timeline item becomes one event, sorted chronologically by the
  item's `timestamp` — when the thing happened, not `created_at` (when
  it was added to the timeline). The `title` is kept verbatim, with the
  markdown `description` appended when present.
- The creator becomes the source: `incidentio:Shiva S` for a user,
  `incidentio:CI pipeline` for an API key, a workflow name, or an alert
  title. Items with no creator are attributed to `incidentio:system`.
- If you also include the incident object (`GET /v2/incidents/{id}`)
  under an `"incident"` key, one header event is added — "Incident
  INC-142 declared: CheckoutLatencyHigh … (severity: SEV-2, status:
  Investigating)" — and a declaration timeline item at the same second
  is deduplicated against it. Items with an empty title or an
  unparseable timestamp are skipped, and the import reports how many it
  dropped.

Try it with the bundled example (the same fictional incident as the
sample timeline):

```bash
pmc import incidentio examples/sample-incidentio-export.json -o timeline.json
```

## Evaluating a draft

`pmc eval` is a deterministic pre-check you run before a human reviews a
draft — no model call, no network:

```bash
pmc eval postmortem.md --timeline timeline.json
pmc eval postmortem.md --timeline timeline.json --format json --min-score 80
```

It scores six mechanical checks (0–100): the eight required sections,
numeric grounding (unit-bearing numbers like `27 min` or `98%` that appear
nowhere in the source timeline are flagged for the reviewer — a proxy for
hallucination, not proof of it), `(inferred)`/`(unknown)` marking and an
Impact section that admits what is not known, blameless language,
action-item quality (specific, role-owned, P0/P1/P2, Prevent/Detect/
Mitigate — "improve monitoring" fails), and timeline coverage. With
`--reference real-postmortem.md` it also reports a comparison against a
reference postmortem (sections, length, action-item count), reported
rather than scored. What it cannot measure — time saved, reviewer
correction rate, true hallucination rate, whether action items get done —
still needs a human reviewer; the harness exists so that reviewer starts
from a draft whose mechanical failures are already listed. Try it on the
bundled synthetic example:

```bash
pmc eval examples/sample-postmortem.md --timeline examples/sample-timeline.json
```

## Publishing to Confluence or Notion

Most teams keep postmortems in Confluence or Notion, not in a repo.
Convert a draft deterministically — no model call, no network:

```bash
pmc convert postmortem.md --format confluence -o postmortem.confluence.txt
pmc convert postmortem.md --format notion -o postmortem.notion.md
# or generate straight into the target format:
pmc generate timeline.json --format confluence -o postmortem.confluence.txt
```

Confluence output is wiki markup (paste via Insert → Markup): headings,
tables (including the action-item table), lists, links, and inline code are
converted; anything unrecognised passes through as plain text rather than
being dropped. Notion imports Markdown natively, so that target only strips
HTML comments and clamps h4–h6 to h3 (Notion has three heading levels).

## How it works

1. **Parse & validate** the timeline (`timeline.py`)
2. **Build a blameless-postmortem prompt** with 5-whys root-cause guidance
   and strict "don't invent facts" rules (`prompts.py`)
3. **Call the LLM** via the OpenAI chat-completions API (`generator.py`)
4. **Output Markdown** to stdout or a file

The prompt explicitly marks inferences as `(inferred)` and unknowns as
`(unknown)` — a draft is a starting point, not the truth. Always review
before sharing.

## Development

```bash
pip install -e ".[dev]" 2>/dev/null || pip install -e .
python -m pytest
```

## Roadmap

- [x] Import timelines directly from Slack exports (`pmc import slack`)
- [x] Import timelines directly from PagerDuty exports (`pmc import pagerduty`)
- [x] Import timelines directly from incident.io exports (`pmc import incidentio`)
- [x] `--format confluence|notion` output targets (`pmc generate --format ...`, `pmc convert draft.md --format ...`)
- [ ] Action-item tracking (open GitHub/Jira issues from the table)
- [x] Eval harness scoring draft quality against the source timeline (`pmc eval`, with `--reference` comparison against a real postmortem)

Contributions welcome — see [CONTRIBUTING.md](CONTRIBUTING.md).

## License

MIT — see [LICENSE](LICENSE).

## Citation

If you use postmortem-copilot in your work, please cite it using the metadata in [CITATION.cff](CITATION.cff) — GitHub's "Cite this repository" button uses the same file. Author: Shiva Sampathi.

## Related tools

Part of a small set of deterministic, local-first reliability tools by the same author:

- [k8s-timeline](https://github.com/agentbantu-wq/k8s-timeline) — reconstruct a Kubernetes incident timeline from cluster state
- [sentinel](https://github.com/agentbantu-wq/sentinel) — AI-native on-call and incident response platform; deterministic paging, no LLM in the paging path
- [alertnoise](https://github.com/agentbantu-wq/alertnoise) — audit alert history for noisy, flapping, non-actionable pages
- [code-relay](https://github.com/agentbantu-wq/code-relay) — AI SRE reliability reviewer for code changes (error budgets, SLO and paging risk)
