"""Tests for the Slack export importer."""

import json

import pytest

from postmortem_copilot.importers import load_slack_export


def write_export(tmp_path, data, name="export.json"):
    path = tmp_path / name
    path.write_text(json.dumps(data), encoding="utf-8")
    return str(path)


def msg(ts, text, **extra):
    m = {"type": "message", "ts": ts, "text": text}
    m.update(extra)
    return m


def test_epoch_converted_to_iso_utc(tmp_path):
    # 2026-09-18T14:02:11Z
    path = write_export(
        tmp_path, [msg("1789740131.000000", "Firing: CheckoutLatencyHigh", user="U01")]
    )
    events, skipped = load_slack_export(path)
    assert len(events) == 1
    assert events[0].timestamp == "2026-09-18T14:02:11Z"
    assert events[0].source == "slack:U01"
    assert skipped == 0


def test_messages_sorted_chronologically(tmp_path):
    path = write_export(
        tmp_path,
        [
            msg("1789740451.000000", "second", user="U01"),
            msg("1789740131.000000", "first", user="U01"),
        ],
    )
    events, _ = load_slack_export(path)
    assert [e.message for e in events] == ["first", "second"]


def test_housekeeping_subtypes_skipped(tmp_path):
    path = write_export(
        tmp_path,
        [
            msg("1789740131.000000", "someone joined", user="U01", subtype="channel_join"),
            msg("1789740132.000000", "topic set", user="U01", subtype="channel_topic"),
            msg("1789740133.000000", "real signal", user="U01"),
        ],
    )
    events, skipped = load_slack_export(path)
    assert [e.message for e in events] == ["real signal"]
    assert skipped == 2


def test_empty_text_skipped(tmp_path):
    path = write_export(
        tmp_path,
        [
            msg("1789740131.000000", "   ", user="U01"),
            msg("1789740132.000000", "", user="U01"),
            msg("1789740133.000000", "kept", user="U01"),
        ],
    )
    events, skipped = load_slack_export(path)
    assert [e.message for e in events] == ["kept"]
    assert skipped == 2


def test_bot_message_uses_username(tmp_path):
    path = write_export(
        tmp_path,
        [
            msg(
                "1789740131.000000",
                "checkout-api v2.14.3 deployed",
                subtype="bot_message",
                username="deploy-bot",
                bot_id="B01",
            )
        ],
    )
    events, _ = load_slack_export(path)
    assert events[0].source == "slack:deploy-bot"


def test_display_name_prefers_profile_over_user_id(tmp_path):
    path = write_export(
        tmp_path,
        [
            msg(
                "1789740131.000000",
                "Rolling back now",
                user="U01234",
                user_profile={"display_name": "oncall", "real_name": "Shiva S"},
            )
        ],
    )
    events, _ = load_slack_export(path)
    assert events[0].source == "slack:oncall"


def test_attachment_fallback_text_used_when_text_empty(tmp_path):
    path = write_export(
        tmp_path,
        [
            msg(
                "1789740131.000000",
                "",
                subtype="bot_message",
                username="alertmanager",
                attachments=[{"fallback": "Firing: CheckoutLatencyHigh"}],
            )
        ],
    )
    events, skipped = load_slack_export(path)
    assert len(events) == 1
    assert events[0].message == "Firing: CheckoutLatencyHigh"
    assert skipped == 0


def test_messages_key_wrapper_accepted(tmp_path):
    path = write_export(
        tmp_path, {"messages": [msg("1789740131.000000", "hi", user="U01")]}
    )
    events, _ = load_slack_export(path)
    assert len(events) == 1


def test_unparseable_ts_skipped_not_fatal(tmp_path):
    path = write_export(
        tmp_path,
        [
            msg("not-a-timestamp", "bad ts", user="U01"),
            msg("1789740131.000000", "good ts", user="U01"),
        ],
    )
    events, skipped = load_slack_export(path)
    assert [e.message for e in events] == ["good ts"]
    assert skipped == 1


def test_not_an_array_raises(tmp_path):
    path = write_export(tmp_path, {"channel": "incidents"})
    with pytest.raises(ValueError, match="JSON array of messages"):
        load_slack_export(path)


def test_empty_after_filtering_raises(tmp_path):
    path = write_export(
        tmp_path, [msg("1789740131.000000", "joined", subtype="channel_join")]
    )
    with pytest.raises(ValueError, match="No usable messages"):
        load_slack_export(path)


def test_bad_json_raises(tmp_path):
    path = tmp_path / "export.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        load_slack_export(str(path))


def test_missing_file_raises(tmp_path):
    with pytest.raises(OSError):
        load_slack_export(str(tmp_path / "nope.json"))


def test_cli_import_writes_timeline(tmp_path):
    from postmortem_copilot.cli import main
    from postmortem_copilot.timeline import load_timeline

    export = write_export(
        tmp_path,
        [
            msg("1789740451.000000", "second", user="U01"),
            msg("1789740131.000000", "first", user="U01"),
        ],
    )
    out = tmp_path / "timeline.json"
    assert main(["import", "slack", export, "-o", str(out)]) == 0
    events = load_timeline(str(out))
    assert [e.message for e in events] == ["first", "second"]


def test_cli_import_missing_file_returns_1(tmp_path, capsys):
    from postmortem_copilot.cli import main

    assert main(["import", "slack", str(tmp_path / "nope.json")]) == 1
    assert "Error reading Slack export" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# PagerDuty importer
# ---------------------------------------------------------------------------

from postmortem_copilot.importers import load_pagerduty_export


def pd_entry(ts, entry_type, **extra):
    e = {"type": entry_type, "created_at": ts}
    e.update(extra)
    return e


def pd_agent(name):
    return {"id": "PUSER01", "summary": name, "type": "user_reference"}


def test_pd_summary_kept_verbatim_and_agent_as_source(tmp_path):
    path = write_export(
        tmp_path,
        {
            "log_entries": [
                pd_entry(
                    "2026-09-18T14:05:44Z",
                    "acknowledge_log_entry",
                    agent=pd_agent("Shiva S"),
                    summary="Incident acknowledged by Shiva S",
                )
            ]
        },
    )
    events, skipped = load_pagerduty_export(path)
    assert len(events) == 1
    assert events[0].timestamp == "2026-09-18T14:05:44Z"
    assert events[0].source == "pagerduty:Shiva S"
    assert events[0].message == "Incident acknowledged by Shiva S"
    assert skipped == 0


def test_pd_offset_timestamp_normalised_to_utc(tmp_path):
    path = write_export(
        tmp_path,
        {
            "log_entries": [
                pd_entry(
                    "2026-09-18T07:05:44-07:00",
                    "acknowledge_log_entry",
                    agent=pd_agent("Shiva S"),
                    summary="Incident acknowledged by Shiva S",
                )
            ]
        },
    )
    events, _ = load_pagerduty_export(path)
    assert events[0].timestamp == "2026-09-18T14:05:44Z"


def test_pd_entries_sorted_chronologically(tmp_path):
    path = write_export(
        tmp_path,
        {
            "log_entries": [
                pd_entry("2026-09-18T14:24:50Z", "resolve_log_entry", summary="resolved"),
                pd_entry("2026-09-18T14:02:11Z", "trigger_log_entry", summary="triggered"),
            ]
        },
    )
    events, _ = load_pagerduty_export(path)
    assert [e.message for e in events] == ["triggered", "resolved"]


def test_pd_notify_entries_skipped(tmp_path):
    path = write_export(
        tmp_path,
        {
            "log_entries": [
                pd_entry(
                    "2026-09-18T14:02:12Z",
                    "notify_log_entry",
                    channel={"type": "sms"},
                    summary="Notification sent via SMS",
                ),
                pd_entry(
                    "2026-09-18T14:02:13Z",
                    "notify_log_entry",
                    channel={"type": "push_notification"},
                    summary="Notification sent via push",
                ),
                pd_entry("2026-09-18T14:05:44Z", "acknowledge_log_entry", summary="acked"),
            ]
        },
    )
    events, skipped = load_pagerduty_export(path)
    assert [e.message for e in events] == ["acked"]
    assert skipped == 2


def test_pd_reference_suffix_treated_as_base_type(tmp_path):
    path = write_export(
        tmp_path,
        {
            "log_entries": [
                pd_entry(
                    "2026-09-18T14:02:12Z",
                    "notify_log_entry_reference",
                    summary="Notification sent via SMS",
                ),
                pd_entry("2026-09-18T14:05:44Z", "acknowledge_log_entry_reference", summary="acked"),
            ]
        },
    )
    events, skipped = load_pagerduty_export(path)
    assert [e.message for e in events] == ["acked"]
    assert skipped == 1


def test_pd_note_used_when_no_summary(tmp_path):
    path = write_export(
        tmp_path,
        {
            "log_entries": [
                pd_entry(
                    "2026-09-18T14:16:37Z",
                    "annotate_log_entry",
                    agent=pd_agent("Shiva S"),
                    note="Cache hit ratio dropped 98% -> 41%.",
                )
            ]
        },
    )
    events, _ = load_pagerduty_export(path)
    assert events[0].message == "Cache hit ratio dropped 98% -> 41%."
    assert events[0].source == "pagerduty:Shiva S"


def test_pd_derived_message_when_no_summary_or_note(tmp_path):
    path = write_export(
        tmp_path,
        {
            "log_entries": [
                pd_entry(
                    "2026-09-18T14:24:50Z",
                    "resolve_log_entry",
                    agent=pd_agent("Shiva S"),
                )
            ]
        },
    )
    events, _ = load_pagerduty_export(path)
    assert events[0].message == "Resolved by Shiva S"


def test_pd_missing_agent_falls_back_to_system(tmp_path):
    path = write_export(
        tmp_path,
        {"log_entries": [pd_entry("2026-09-18T14:02:11Z", "trigger_log_entry", summary="triggered")]},
    )
    events, _ = load_pagerduty_export(path)
    assert events[0].source == "pagerduty:system"


def test_pd_incident_header_added_and_trigger_deduped(tmp_path):
    path = write_export(
        tmp_path,
        {
            "incident": {
                "incident_number": 142,
                "title": "CheckoutLatencyHigh — p99 latency > 2s for 5m",
                "service": {"summary": "checkout-api"},
                "urgency": "high",
                "created_at": "2026-09-18T14:02:11Z",
            },
            "log_entries": [
                pd_entry("2026-09-18T14:02:11Z", "trigger_log_entry", summary="Incident triggered via API"),
                pd_entry("2026-09-18T14:05:44Z", "acknowledge_log_entry", summary="acked"),
            ],
        },
    )
    events, skipped = load_pagerduty_export(path)
    assert len(events) == 2
    assert events[0].source == "pagerduty:incident"
    assert events[0].message == (
        "Incident #142 triggered: CheckoutLatencyHigh — p99 latency > 2s for 5m "
        "(service: checkout-api, urgency: high)"
    )
    assert events[1].message == "acked"
    assert skipped == 1  # the duplicate trigger entry


def test_pd_bare_list_accepted(tmp_path):
    path = write_export(
        tmp_path,
        [pd_entry("2026-09-18T14:05:44Z", "acknowledge_log_entry", summary="acked")],
    )
    events, _ = load_pagerduty_export(path)
    assert len(events) == 1


def test_pd_unparseable_ts_skipped_not_fatal(tmp_path):
    path = write_export(
        tmp_path,
        {
            "log_entries": [
                pd_entry("not-a-timestamp", "acknowledge_log_entry", summary="bad ts"),
                pd_entry("2026-09-18T14:05:44Z", "acknowledge_log_entry", summary="good ts"),
            ]
        },
    )
    events, skipped = load_pagerduty_export(path)
    assert [e.message for e in events] == ["good ts"]
    assert skipped == 1


def test_pd_not_an_export_raises(tmp_path):
    path = write_export(tmp_path, {"service": "checkout-api"})
    with pytest.raises(ValueError, match="log entries"):
        load_pagerduty_export(path)


def test_pd_empty_after_filtering_raises(tmp_path):
    path = write_export(
        tmp_path,
        {"log_entries": [pd_entry("2026-09-18T14:02:12Z", "notify_log_entry", summary="ping")]},
    )
    with pytest.raises(ValueError, match="No usable log entries"):
        load_pagerduty_export(path)


def test_pd_cli_import_writes_timeline(tmp_path):
    from postmortem_copilot.cli import main
    from postmortem_copilot.timeline import load_timeline

    export = write_export(
        tmp_path,
        {
            "log_entries": [
                pd_entry("2026-09-18T14:24:50Z", "resolve_log_entry", summary="resolved"),
                pd_entry("2026-09-18T14:02:11Z", "trigger_log_entry", summary="triggered"),
            ]
        },
    )
    out = tmp_path / "timeline.json"
    assert main(["import", "pagerduty", export, "-o", str(out)]) == 0
    events = load_timeline(str(out))
    assert [e.message for e in events] == ["triggered", "resolved"]


def test_pd_cli_import_missing_file_returns_1(tmp_path, capsys):
    from postmortem_copilot.cli import main

    assert main(["import", "pagerduty", str(tmp_path / "nope.json")]) == 1
    assert "Error reading PagerDuty export" in capsys.readouterr().err


from postmortem_copilot.importers import load_incidentio_export


def io_item(timestamp, title, **extra):
    item = {
        "id": "01J8X1A2B3C4D5E6F7G8H9J1A",
        "incident_id": "01J8X1A2B3C4D5E6F7G8H9J0K",
        "timestamp": timestamp,
        "title": title,
        "created_at": timestamp,
        "updated_at": timestamp,
    }
    item.update(extra)
    return item


def io_user(name):
    return {
        "user": {
            "id": "01J8X1A2B3C4D5E6F7G8H9J1U",
            "name": name,
            "email": "shiva@example.com",
            "role": "owner",
        }
    }


def test_io_title_and_description_kept_verbatim_and_creator_as_source(tmp_path):
    path = write_export(
        tmp_path,
        {
            "incident_timeline_items": [
                io_item(
                    "2026-09-18T14:16:37Z",
                    "Hypothesis: cache stampede",
                    description="v2.14.3 changed pricing-cache TTL from 300s to 30s.",
                    creator=io_user("Shiva S"),
                )
            ]
        },
    )
    events, skipped = load_incidentio_export(path)
    assert len(events) == 1
    assert events[0].timestamp == "2026-09-18T14:16:37Z"
    assert events[0].source == "incidentio:Shiva S"
    assert events[0].message == (
        "Hypothesis: cache stampede — "
        "v2.14.3 changed pricing-cache TTL from 300s to 30s."
    )
    assert skipped == 0


def test_io_timestamp_is_ordering_key_not_created_at(tmp_path):
    # The item added to the timeline later describes the earlier moment:
    # ordering must follow `timestamp`, not `created_at`.
    path = write_export(
        tmp_path,
        {
            "incident_timeline_items": [
                io_item(
                    "2026-09-18T14:05:44Z",
                    "Acknowledged",
                    created_at="2026-09-18T14:30:00Z",
                    creator=io_user("Shiva S"),
                ),
                io_item(
                    "2026-09-18T14:10:00Z",
                    "Deployed checkout-api v2.14.3",
                    created_at="2026-09-18T14:06:00Z",
                    creator={"api_key": {"id": "K1", "name": "CI pipeline"}},
                ),
            ]
        },
    )
    events, _ = load_incidentio_export(path)
    assert [e.message for e in events] == [
        "Acknowledged",
        "Deployed checkout-api v2.14.3",
    ]


def test_io_offset_timestamp_normalised_to_utc(tmp_path):
    path = write_export(
        tmp_path,
        {
            "incident_timeline_items": [
                io_item(
                    "2026-09-18T16:05:44+02:00",
                    "Acknowledged",
                    creator=io_user("Shiva S"),
                )
            ]
        },
    )
    events, _ = load_incidentio_export(path)
    assert events[0].timestamp == "2026-09-18T14:05:44Z"


def test_io_items_sorted_chronologically(tmp_path):
    path = write_export(
        tmp_path,
        {
            "incident_timeline_items": [
                io_item("2026-09-18T14:24:50Z", "Incident resolved", creator=io_user("Shiva S")),
                io_item("2026-09-18T14:05:44Z", "Acknowledged", creator=io_user("Shiva S")),
            ]
        },
    )
    events, _ = load_incidentio_export(path)
    assert [e.message for e in events] == ["Acknowledged", "Incident resolved"]


def test_io_title_only_when_no_description(tmp_path):
    path = write_export(
        tmp_path,
        {"incident_timeline_items": [io_item("2026-09-18T14:19:05Z", "Rolled back to v2.14.2", creator=io_user("Shiva S"))]},
    )
    events, _ = load_incidentio_export(path)
    assert events[0].message == "Rolled back to v2.14.2"


def test_io_api_key_workflow_and_alert_creators(tmp_path):
    path = write_export(
        tmp_path,
        {
            "incident_timeline_items": [
                io_item(
                    "2026-09-18T14:11:02Z",
                    "Deployed checkout-api v2.14.3",
                    creator={"api_key": {"id": "K1", "name": "CI pipeline"}},
                ),
                io_item(
                    "2026-09-18T14:12:00Z",
                    "Escalation policy ran",
                    creator={"workflow": {"id": "W1", "name": "Page the on-call"}},
                ),
                io_item(
                    "2026-09-18T14:13:00Z",
                    "Alert fired",
                    creator={"alert": {"id": "A1", "title": "CheckoutLatencyHigh"}},
                ),
            ]
        },
    )
    events, _ = load_incidentio_export(path)
    assert [e.source for e in events] == [
        "incidentio:CI pipeline",
        "incidentio:Page the on-call",
        "incidentio:CheckoutLatencyHigh",
    ]


def test_io_missing_creator_falls_back_to_system(tmp_path):
    path = write_export(
        tmp_path,
        {"incident_timeline_items": [io_item("2026-09-18T14:05:44Z", "Acknowledged")]},
    )
    events, _ = load_incidentio_export(path)
    assert events[0].source == "incidentio:system"


def test_io_incident_header_added_and_declared_item_deduped(tmp_path):
    path = write_export(
        tmp_path,
        {
            "incident": {
                "reference": "INC-142",
                "name": "CheckoutLatencyHigh — p99 latency > 2s for 5m",
                "severity": {"id": "S1", "name": "SEV-2", "rank": 2},
                "incident_status": {"id": "ST1", "name": "Investigating", "category": "live"},
                "created_at": "2026-09-18T14:02:11Z",
            },
            "incident_timeline_items": [
                io_item("2026-09-18T14:02:11Z", "Incident declared", creator=io_user("Shiva S")),
                io_item("2026-09-18T14:05:44Z", "Acknowledged", creator=io_user("Shiva S")),
            ],
        },
    )
    events, skipped = load_incidentio_export(path)
    assert len(events) == 2
    assert events[0].source == "incidentio:incident"
    assert events[0].message == (
        "Incident INC-142 declared: CheckoutLatencyHigh — p99 latency > 2s for 5m "
        "(severity: SEV-2, status: Investigating)"
    )
    assert events[1].message == "Acknowledged"
    assert skipped == 1  # the declaration item restating the header


def test_io_bare_list_accepted(tmp_path):
    path = write_export(
        tmp_path,
        [io_item("2026-09-18T14:05:44Z", "Acknowledged", creator=io_user("Shiva S"))],
    )
    events, _ = load_incidentio_export(path)
    assert len(events) == 1


def test_io_unparseable_ts_skipped_not_fatal(tmp_path):
    path = write_export(
        tmp_path,
        {
            "incident_timeline_items": [
                io_item("not-a-timestamp", "Broken entry", creator=io_user("Shiva S")),
                io_item("2026-09-18T14:05:44Z", "Acknowledged", creator=io_user("Shiva S")),
            ]
        },
    )
    events, skipped = load_incidentio_export(path)
    assert [e.message for e in events] == ["Acknowledged"]
    assert skipped == 1


def test_io_empty_title_skipped(tmp_path):
    path = write_export(
        tmp_path,
        {
            "incident_timeline_items": [
                io_item("2026-09-18T14:05:44Z", "", creator=io_user("Shiva S")),
                io_item("2026-09-18T14:06:00Z", "Acknowledged", creator=io_user("Shiva S")),
            ]
        },
    )
    events, skipped = load_incidentio_export(path)
    assert [e.message for e in events] == ["Acknowledged"]
    assert skipped == 1


def test_io_not_an_export_raises(tmp_path):
    path = write_export(tmp_path, {"something_else": []})
    with pytest.raises(ValueError, match="incident.io export"):
        load_incidentio_export(path)


def test_io_empty_after_filtering_raises(tmp_path):
    path = write_export(
        tmp_path,
        {"incident_timeline_items": [io_item("2026-09-18T14:05:44Z", "")]},
    )
    with pytest.raises(ValueError, match="No usable timeline items"):
        load_incidentio_export(path)


def test_io_cli_import_writes_timeline(tmp_path):
    from postmortem_copilot.cli import main
    from postmortem_copilot.timeline import load_timeline

    export = write_export(
        tmp_path,
        {
            "incident_timeline_items": [
                io_item("2026-09-18T14:24:50Z", "Incident resolved", creator=io_user("Shiva S")),
                io_item("2026-09-18T14:02:11Z", "Incident declared", creator=io_user("Shiva S")),
            ]
        },
    )
    out = tmp_path / "timeline.json"
    assert main(["import", "incidentio", export, "-o", str(out)]) == 0
    events = load_timeline(str(out))
    assert [e.message for e in events] == ["Incident declared", "Incident resolved"]


def test_io_cli_import_missing_file_returns_1(tmp_path, capsys):
    from postmortem_copilot.cli import main

    assert main(["import", "incidentio", str(tmp_path / "nope.json")]) == 1
    assert "Error reading incident.io export" in capsys.readouterr().err
