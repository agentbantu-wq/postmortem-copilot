"""Import incident timelines from chat / incident-platform exports.

Supported formats (more to come):

- ``slack`` — a Slack channel export: a JSON array of message objects, the
  shape Slack's export tool writes (one file per channel per day), or an
  object with a ``"messages"`` key holding that array.
- ``pagerduty`` — a PagerDuty incident export: the JSON returned by
  ``GET /incidents/{id}/log_entries`` (an object with a ``"log_entries"``
  key), optionally combined with the incident object itself under
  ``"incident"`` (``GET /incidents/{id}``), or a bare JSON array of
  log-entry objects.
- ``incidentio`` — an incident.io incident export: the JSON returned by
  ``GET /v2/incident_timeline_items`` (an object with an
  ``"incident_timeline_items"`` key), optionally combined with the
  incident object itself under ``"incident"`` (``GET /v2/incidents/{id}``),
  or a bare JSON array of timeline-item objects. Field shapes are the
  ones in incident.io's public OpenAPI spec (``IncidentTimelineItemV2``):
  each item has a ``timestamp`` (when the thing happened — the ordering
  key, not ``created_at``), a ``title``, an optional markdown
  ``description``, and a ``creator`` (one of ``user`` / ``api_key`` /
  ``workflow`` / ``alert``).

Slack messages are noisy by nature, so the importer is deliberately
lenient: it keeps every message with usable text, skips channel
housekeeping (joins/leaves/topic changes), and reports how many messages
it skipped. Nothing is silently reworded — the message text is kept
verbatim, including ``<@U...>`` mention markup, so the timeline stays a
faithful record of what was said.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

from .timeline import Event

# Slack message subtypes that carry no incident signal: membership changes
# and channel-metadata housekeeping. Everything else with non-empty text is
# kept — including ``bot_message`` posts, because deploy bots and alert bots
# are often the most reliable signal in an incident channel.
SKIPPED_SUBTYPES = frozenset(
    {
        "channel_join",
        "channel_leave",
        "channel_topic",
        "channel_purpose",
        "channel_name",
        "channel_archive",
        "channel_unarchive",
        "pinned_item",
        "unpinned_item",
        "reminder_add",
    }
)


def _epoch_to_iso(ts: object) -> str:
    """Convert a Slack epoch timestamp (``"1726509731.123456"``) to ISO-8601 UTC."""
    seconds = float(ts)  # raises ValueError/TypeError for garbage input
    return (
        datetime.fromtimestamp(seconds, tz=timezone.utc)
        .strftime("%Y-%m-%dT%H:%M:%SZ")
    )


def _display_name(message: dict) -> str:
    """Best human-readable name for the message author."""
    if message.get("username"):
        return str(message["username"])
    profile = message.get("user_profile")
    if isinstance(profile, dict):
        for key in ("display_name", "real_name"):
            if profile.get(key):
                return str(profile[key])
    if message.get("user"):
        return str(message["user"])
    if message.get("bot_id"):
        return str(message["bot_id"])
    return "unknown"


def _message_text(message: dict) -> str:
    """Message text, falling back to attachment text for bot posts.

    Alert bots often post with an empty ``text`` and the content in
    ``attachments[].fallback`` (or ``attachments[].text``).
    """
    text = str(message.get("text") or "").strip()
    if text:
        return text
    attachments = message.get("attachments")
    if isinstance(attachments, list):
        parts = []
        for att in attachments:
            if isinstance(att, dict):
                for key in ("fallback", "text"):
                    if att.get(key):
                        parts.append(str(att[key]).strip())
        text = " ".join(p for p in parts if p)
    return text


def load_slack_export(path: str) -> tuple[list[Event], int]:
    """Load a Slack channel export into timeline events.

    Returns ``(events, skipped)`` where ``events`` are chronologically
    sorted :class:`~postmortem_copilot.timeline.Event` objects and
    ``skipped`` is the number of messages dropped (housekeeping subtypes,
    empty text, or unparseable timestamps).

    Raises ``ValueError`` if the file is not a Slack export at all, or if
    no usable messages remain after filtering.
    """
    with open(path, encoding="utf-8") as f:
        data = json.load(f)

    if isinstance(data, dict) and "messages" in data:
        data = data["messages"]

    if not isinstance(data, list):
        raise ValueError(
            "Slack export must be a JSON array of messages "
            "(or an object with a 'messages' key)."
        )

    events: list[Event] = []
    skipped = 0
    for i, message in enumerate(data):
        if not isinstance(message, dict):
            skipped += 1
            continue
        if message.get("subtype") in SKIPPED_SUBTYPES:
            skipped += 1
            continue
        text = _message_text(message)
        if not text:
            skipped += 1
            continue
        try:
            timestamp = _epoch_to_iso(message.get("ts"))
        except (TypeError, ValueError, OverflowError, OSError):
            skipped += 1
            continue
        events.append(
            Event(
                timestamp=timestamp,
                source=f"slack:{_display_name(message)}",
                message=text,
            )
        )

    if not events:
        raise ValueError(
            "No usable messages in Slack export "
            f"({len(data)} messages read, {skipped} skipped)."
        )

    events.sort(key=lambda e: e.sort_key())
    return events, skipped


# ---------------------------------------------------------------------------
# PagerDuty
# ---------------------------------------------------------------------------

# Log-entry types whose only job is paging: one entry per SMS / phone /
# email / push attempt, dozens per incident. They say nothing about what
# happened in the incident, so they are skipped (and counted) rather than
# kept. The ``_reference`` suffixed variants are the same entry as seen
# through list endpoints — strip the suffix before deciding.
NOTIFY_TYPES = frozenset({"notify_log_entry"})

# Human verbs for entries that carry no ``summary`` / ``note`` of their own.
# PagerDuty log entries normally ship a ``summary`` ("Incident acknowledged
# by Jane Doe"); this is only the fallback for hand-built or truncated
# exports.
ENTRY_VERBS = {
    "trigger_log_entry": "Triggered",
    "acknowledge_log_entry": "Acknowledged",
    "unacknowledge_log_entry": "Unacknowledged",
    "assign_log_entry": "Assigned",
    "escalate_log_entry": "Escalated",
    "resolve_log_entry": "Resolved",
    "snooze_log_entry": "Snoozed",
    "annotate_log_entry": "Annotated",
    "status_update_log_entry": "Status update",
    "responder_request_log_entry": "Responder requested",
    "delegate_log_entry": "Delegated",
    "urgency_change_log_entry": "Urgency changed",
}


def _iso_to_utc(value: object) -> str:
    """Normalise an ISO-8601 timestamp to ``YYYY-MM-DDTHH:MM:SSZ`` (UTC)."""
    text = str(value).strip()
    parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _base_entry_type(entry: dict) -> str:
    """Log-entry type with the ``_reference`` list-endpoint suffix removed."""
    raw = str(entry.get("type") or "")
    if raw.endswith("_reference"):
        raw = raw[: -len("_reference")]
    return raw


def _agent_name(entry: dict) -> str:
    """Best human-readable name for the log entry's agent."""
    agent = entry.get("agent")
    if isinstance(agent, dict) and agent.get("summary"):
        return str(agent["summary"])
    return "system"


def _entry_message(entry: dict) -> str:
    """Best human-readable text for a log entry.

    Preference order: PagerDuty's own ``summary`` (verbatim), then an
    annotation/status-update ``note``, then a derived verb + agent name.
    """
    summary = str(entry.get("summary") or "").strip()
    if summary:
        return summary
    note = str(entry.get("note") or "").strip()
    if note:
        return note
    verb = ENTRY_VERBS.get(_base_entry_type(entry), "Logged")
    agent = _agent_name(entry)
    if agent == "system":
        return verb
    return f"{verb} by {agent}"


def _incident_header_event(incident: dict) -> Event | None:
    """One header event from the incident object, or ``None`` if unusable."""
    created_at = incident.get("created_at")
    title = str(incident.get("title") or "").strip()
    if not created_at or not title:
        return None
    try:
        timestamp = _iso_to_utc(created_at)
    except ValueError:
        return None
    number = incident.get("incident_number")
    service = incident.get("service")
    service_name = ""
    if isinstance(service, dict) and service.get("summary"):
        service_name = str(service["summary"])
    urgency = str(incident.get("urgency") or "").strip()
    parts = [f"Incident #{number} triggered: {title}" if number else f"Incident triggered: {title}"]
    details = []
    if service_name:
        details.append(f"service: {service_name}")
    if urgency:
        details.append(f"urgency: {urgency}")
    if details:
        parts.append(f"({', '.join(details)})")
    return Event(
        timestamp=timestamp,
        source="pagerduty:incident",
        message=" ".join(parts),
    )


def load_pagerduty_export(path: str) -> tuple[list[Event], int]:
    """Load a PagerDuty incident export into timeline events.

    Accepts the JSON from ``GET /incidents/{id}/log_entries`` (an object
    with a ``"log_entries"`` key), that object combined with the incident
    object under ``"incident"``, or a bare JSON array of log-entry objects.

    Returns ``(events, skipped)`` where ``events`` are chronologically
    sorted :class:`~postmortem_copilot.timeline.Event` objects and
    ``skipped`` counts the entries dropped (paging/notify entries,
    entries with no usable text, or unparseable timestamps).

    Raises ``ValueError`` if the file is not a PagerDuty export at all, or
    if no usable entries remain after filtering.
    """
    with open(path, encoding="utf-8") as f:
        data = json.load(f)

    incident = None
    if isinstance(data, dict):
        incident = data.get("incident")
        data = data.get("log_entries", data)

    if not isinstance(data, list):
        raise ValueError(
            "PagerDuty export must be a JSON array of log entries "
            "(or an object with a 'log_entries' key)."
        )

    events: list[Event] = []
    skipped = 0
    header = _incident_header_event(incident) if isinstance(incident, dict) else None
    for entry in data:
        if not isinstance(entry, dict):
            skipped += 1
            continue
        entry_type = _base_entry_type(entry)
        if entry_type in NOTIFY_TYPES:
            skipped += 1
            continue
        message = _entry_message(entry)
        if not message:
            skipped += 1
            continue
        try:
            timestamp = _iso_to_utc(entry.get("created_at"))
        except (TypeError, ValueError):
            skipped += 1
            continue
        # The incident header already says the incident triggered at this
        # instant; a trigger log entry at the same second would duplicate it.
        if (
            header is not None
            and entry_type == "trigger_log_entry"
            and timestamp == header.timestamp
        ):
            skipped += 1
            continue
        events.append(
            Event(
                timestamp=timestamp,
                source=f"pagerduty:{_agent_name(entry)}",
                message=message,
            )
        )

    if header is not None:
        events.append(header)

    if not events:
        raise ValueError(
            "No usable log entries in PagerDuty export "
            f"({len(data)} entries read, {skipped} skipped)."
        )

    events.sort(key=lambda e: e.sort_key())
    return events, skipped


# ---------------------------------------------------------------------------
# incident.io
# ---------------------------------------------------------------------------

# A timeline item whose title is exactly this, at the same second as the
# incident header, is the header restated — the curated timeline's
# declaration entry. It is deduplicated against the header, mirroring the
# PagerDuty trigger-entry dedup above.
DECLARED_TITLES = frozenset({"incident declared"})


def _creator_name(item: dict) -> str:
    """Best human-readable name for a timeline item's creator.

    incident.io's ``ActorV2`` carries exactly one of ``user`` (``name``),
    ``api_key`` (``name``), ``workflow`` (``name``) or ``alert`` (``title``).
    """
    creator = item.get("creator")
    if not isinstance(creator, dict):
        return "system"
    user = creator.get("user")
    if isinstance(user, dict) and user.get("name"):
        return str(user["name"])
    for key in ("api_key", "workflow"):
        actor = creator.get(key)
        if isinstance(actor, dict) and actor.get("name"):
            return str(actor["name"])
    alert = creator.get("alert")
    if isinstance(alert, dict) and alert.get("title"):
        return str(alert["title"])
    return "system"


def _item_message(item: dict) -> str:
    """Best human-readable text for a timeline item.

    The ``title`` is always kept verbatim; the markdown ``description``,
    when present, is appended verbatim after it — nothing is reworded,
    so the timeline stays a faithful record of what was written.
    """
    title = str(item.get("title") or "").strip()
    if not title:
        return ""
    description = str(item.get("description") or "").strip()
    if description:
        return f"{title} — {description}"
    return title


def _incidentio_header_event(incident: dict) -> Event | None:
    """One header event from the incident object, or ``None`` if unusable.

    Uses the ``GET /v2/incidents/{id}`` shape: ``reference`` (``"INC-123"``),
    ``name``, ``created_at``, ``severity`` (``{"name": ...}``) and
    ``incident_status`` (``{"name": ..., "category": ...}``).
    """
    created_at = incident.get("created_at")
    name = str(incident.get("name") or "").strip()
    if not created_at or not name:
        return None
    try:
        timestamp = _iso_to_utc(created_at)
    except ValueError:
        return None
    reference = str(incident.get("reference") or "").strip()
    severity = incident.get("severity")
    severity_name = ""
    if isinstance(severity, dict) and severity.get("name"):
        severity_name = str(severity["name"])
    status = incident.get("incident_status")
    status_name = ""
    if isinstance(status, dict) and status.get("name"):
        status_name = str(status["name"])
    if reference:
        headline = f"Incident {reference} declared: {name}"
    else:
        headline = f"Incident declared: {name}"
    details = []
    if severity_name:
        details.append(f"severity: {severity_name}")
    if status_name:
        details.append(f"status: {status_name}")
    if details:
        headline = f"{headline} ({', '.join(details)})"
    return Event(
        timestamp=timestamp,
        source="incidentio:incident",
        message=headline,
    )


def load_incidentio_export(path: str) -> tuple[list[Event], int]:
    """Load an incident.io incident export into timeline events.

    Accepts the JSON from ``GET /v2/incident_timeline_items`` (an object
    with an ``"incident_timeline_items"`` key), that object combined with
    the incident object under ``"incident"``, or a bare JSON array of
    timeline-item objects.

    Returns ``(events, skipped)`` where ``events`` are chronologically
    sorted :class:`~postmortem_copilot.timeline.Event` objects and
    ``skipped`` counts the items dropped (empty title, unparseable
    timestamp, or the declaration item deduplicated against the header).

    Raises ``ValueError`` if the file is not an incident.io export at all,
    or if no usable items remain after filtering.
    """
    with open(path, encoding="utf-8") as f:
        data = json.load(f)

    incident = None
    if isinstance(data, dict):
        incident = data.get("incident")
        data = data.get("incident_timeline_items", data)

    if not isinstance(data, list):
        raise ValueError(
            "incident.io export must be a JSON array of timeline items "
            "(or an object with an 'incident_timeline_items' key)."
        )

    events: list[Event] = []
    skipped = 0
    header = _incidentio_header_event(incident) if isinstance(incident, dict) else None
    for item in data:
        if not isinstance(item, dict):
            skipped += 1
            continue
        message = _item_message(item)
        if not message:
            skipped += 1
            continue
        try:
            timestamp = _iso_to_utc(item.get("timestamp"))
        except (TypeError, ValueError):
            skipped += 1
            continue
        # The incident header already says the incident was declared at
        # this instant; a declaration timeline item at the same second
        # would duplicate it.
        if (
            header is not None
            and str(item.get("title") or "").strip().lower() in DECLARED_TITLES
            and timestamp == header.timestamp
        ):
            skipped += 1
            continue
        events.append(
            Event(
                timestamp=timestamp,
                source=f"incidentio:{_creator_name(item)}",
                message=message,
            )
        )

    if header is not None:
        events.append(header)

    if not events:
        raise ValueError(
            "No usable timeline items in incident.io export "
            f"({len(data)} items read, {skipped} skipped)."
        )

    events.sort(key=lambda e: e.sort_key())
    return events, skipped
