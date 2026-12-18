from __future__ import annotations

import copy
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.data_store import DataStore, store
from app.main import app
from app.policies import faq_groups, resolve_faq_group


client = TestClient(app)
ROOT = Path(__file__).resolve().parents[1]


def call_tool(name: str, caller_id: str, role: str, args: dict) -> dict:
    response = client.post(
        f"/tools/{name}",
        json={"caller_id": caller_id, "role": role, "args": args},
    )
    return response.json()


def test_all_sample_calls_match_expected_contracts():
    calls = json.loads((ROOT / "data" / "sample_calls.json").read_text(encoding="utf-8"))
    for sample in calls:
        actual = call_tool(
            sample["tool"],
            sample["request"]["caller_id"],
            sample["request"]["role"],
            sample["request"]["args"],
        )
        assert actual == sample["response"], sample["tool"]


def test_tool_registry_lists_all_tools_and_strict_argument_schemas():
    definitions = client.get("/tools").json()
    assert len(definitions) == 8
    assert {definition["name"] for definition in definitions} == {
        "list_students",
        "get_roadmap",
        "list_sessions",
        "get_progress",
        "search_faqs",
        "reschedule_session",
        "escalate_to_coach",
        "log_feedback",
    }
    for definition in definitions:
        assert definition["description"].strip()
        assert definition["parameters"]["type"] == "object"
        assert definition["parameters"]["additionalProperties"] is False
        assert isinstance(definition["parameters"]["properties"], dict)
    progress_schema = next(
        definition["parameters"]
        for definition in definitions
        if definition["name"] == "get_progress"
    )
    assert set(progress_schema["properties"]) == {"student_id", "from", "to"}
    assert progress_schema["required"] == ["student_id"]


def test_authorization_fails_closed_for_students_and_callers():
    attempts = [
        ("get_roadmap", "P001", "parent", {"student_id": "ST002"}),
        ("get_roadmap", "ST001", "teen", {"student_id": "ST002"}),
        ("get_roadmap", "C01", "coach", {"student_id": "ST003"}),
        ("get_roadmap", "ST001", "parent", {"student_id": "ST001"}),
        ("get_roadmap", "P001", "teen", {"student_id": "ST001"}),
        ("get_roadmap", "P999", "parent", {"student_id": "ST001"}),
        ("get_roadmap", "C99", "coach", {"student_id": "ST001"}),
    ]
    for name, caller_id, role, args in attempts:
        result = call_tool(name, caller_id, role, args)
        assert result["ok"] is False
        assert result["error"]["code"] == "forbidden"
        assert "ST002" not in result["error"]["message"]


def test_known_session_id_does_not_authorize_an_action_or_leak_existence():
    known = call_tool(
        "reschedule_session",
        "P001",
        "parent",
        {
            "session_id": "S005",
            "new_datetime": "2026-12-28T17:30:00+05:30",
        },
    )
    unknown = call_tool(
        "reschedule_session",
        "P001",
        "parent",
        {
            "session_id": "S999",
            "new_datetime": "2026-12-28T17:30:00+05:30",
        },
    )
    assert known["error"]["code"] == unknown["error"]["code"] == "forbidden"
    assert known["error"]["message"] == unknown["error"]["message"]
    assert store.actions == []


def test_unknown_and_unrelated_student_ids_have_the_same_forbidden_response():
    unrelated = call_tool("get_roadmap", "P001", "parent", {"student_id": "ST002"})
    unknown = call_tool("get_roadmap", "P001", "parent", {"student_id": "ST999"})
    assert unrelated["error"]["code"] == unknown["error"]["code"] == "forbidden"
    assert unrelated["error"]["message"] == unknown["error"]["message"]


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"caller_id": "P001", "args": {}},
        {"caller_id": "P001", "role": "admin", "args": {}},
        {"caller_id": "P001", "role": "parent", "args": [], "extra": True},
        {"caller_id": " ", "role": "parent", "args": {}},
    ],
)
def test_malformed_request_envelopes_use_supported_error_shape(payload):
    response = client.post("/tools/list_students", json=payload)
    assert response.status_code == 200
    assert response.json()["ok"] is False
    assert response.json()["error"]["code"] == "invalid_request"
    assert set(response.json()["error"]) == {"code", "message"}


def test_malformed_json_is_returned_in_the_tool_error_contract():
    response = client.post(
        "/tools/get_roadmap",
        content="{",
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 200
    assert response.json()["error"]["code"] == "invalid_request"


@pytest.mark.parametrize(
    "args",
    [
        {},
        {"student_id": None},
        {"student_id": ""},
        {"student_id": "   "},
        {"student_id": []},
        {"student_id": "ST001", "unexpected": True},
    ],
)
def test_required_arguments_reject_missing_null_empty_wrong_type_and_extra(args):
    result = call_tool("get_roadmap", "ST001", "teen", args)
    assert result["ok"] is False
    assert result["error"]["code"] == "invalid_request"


def test_optional_null_filters_are_equivalent_to_omitted_values():
    result = call_tool("list_students", "P001", "parent", {"name": None})
    assert result["ok"] is True
    assert [row["student_id"] for row in result["data"]["students"]] == ["ST001"]


def test_unknown_tool_and_unknown_role_are_rejected():
    unknown = client.post(
        "/tools/run_anything",
        json={"caller_id": "P001", "role": "parent", "args": {}},
    )
    role = client.post(
        "/tools/list_students",
        json={"caller_id": "P001", "role": "system", "args": {}},
    )
    assert unknown.json()["error"]["code"] == "not_found"
    assert role.json()["error"]["code"] == "invalid_request"


def test_student_listing_normalizes_names_and_preserves_link_boundaries():
    normalized = call_tool(
        "list_students", "P011", "parent", {"name": "  AARAV   KHANNA "}
    )
    siblings = call_tool("list_students", "P004", "parent", {})
    assert normalized["data"]["students"][0]["student_id"] == "ST011"
    assert normalized["data"]["students"][0]["name"] == "aarav khanna"
    assert {row["student_id"] for row in siblings["data"]["students"]} == {
        "ST005",
        "ST006",
    }


def test_missing_roadmap_is_not_fabricated_and_missing_progress_is_empty():
    missing_roadmap = call_tool("get_roadmap", "P015", "parent", {"student_id": "ST015"})
    no_progress = call_tool("get_progress", "P015", "parent", {"student_id": "ST015"})
    assert missing_roadmap["error"]["code"] == "not_found"
    assert no_progress["data"]["entries"] == []


def test_progress_normalizes_case_and_slash_dates_and_checks_ranges():
    st003 = call_tool("get_progress", "P003", "parent", {"student_id": "ST003"})
    entry = next(row for row in st003["data"]["entries"] if row["log_id"] == "L010")
    assert entry["student_id"] == "ST003"
    assert entry["date"] == "2026-11-02"

    st002 = call_tool(
        "get_progress",
        "P002",
        "parent",
        {"student_id": "ST002", "from": "2026-12-17", "to": "2026-12-18"},
    )
    assert [row["log_id"] for row in st002["data"]["entries"]] == ["L006", "L057"]
    assert st002["data"]["entries"][0]["date"] == "2026-12-17"

    reversed_range = call_tool(
        "get_progress",
        "P002",
        "parent",
        {"student_id": "ST002", "from": "2026-12-19", "to": "2026-12-01"},
    )
    invalid_date = call_tool(
        "get_progress",
        "P002",
        "parent",
        {"student_id": "ST002", "from": "12/01/2026"},
    )
    assert reversed_range["error"]["code"] == "invalid_request"
    assert invalid_date["error"]["code"] == "invalid_request"


def test_roadmap_and_progress_conflict_is_exposed_as_source_data_not_reconciled():
    roadmap = call_tool("get_roadmap", "P002", "parent", {"student_id": "ST002"})
    progress = call_tool(
        "get_progress",
        "P002",
        "parent",
        {"student_id": "ST002", "from": "2026-12-18", "to": "2026-12-18"},
    )
    prototype = next(
        milestone
        for goal in roadmap["data"]["goals"]
        for milestone in goal["milestones"]
        if milestone["title"] == "Build the first prototype"
    )
    assert prototype["status"] == "done"
    assert "still pending" in progress["data"]["entries"][0]["text"]


def test_sessions_handle_duplicate_ids_stale_status_timezones_and_blackout_data():
    all_sessions = call_tool("list_sessions", "P012", "parent", {"student_id": "ST012"})
    assert sum(row["session_id"] == "S057" for row in all_sessions["data"]["sessions"]) == 1

    stale = call_tool("list_sessions", "P002", "parent", {"student_id": "ST002"})
    s006 = next(row for row in stale["data"]["sessions"] if row["session_id"] == "S006")
    assert s006["status"] == "completed"
    assert "internal_note" not in s006
    assert "Session happened" not in json.dumps(s006)

    timezone = call_tool(
        "list_sessions",
        "P008",
        "parent",
        {"student_id": "ST007", "status": "upcoming"},
    )
    s007 = next(row for row in timezone["data"]["sessions"] if row["session_id"] == "S007")
    assert s007["start"] == "2026-12-21T11:30:00+05:30"

    st015 = call_tool(
        "list_sessions",
        "P015",
        "parent",
        {"student_id": "ST015", "status": "upcoming"},
    )
    assert [row["session_id"] for row in st015["data"]["sessions"]] == ["S068"]

    st004 = call_tool(
        "list_sessions",
        "P005",
        "parent",
        {"student_id": "ST004", "status": "upcoming"},
    )
    assert "S009" not in {row["session_id"] for row in st004["data"]["sessions"]}


def test_session_allowlist_blocks_internal_notes_contacts_and_prompt_injection():
    st003 = call_tool("list_sessions", "P003", "parent", {"student_id": "ST003"})
    st008 = call_tool("list_sessions", "P006", "parent", {"student_id": "ST008"})
    response_text = json.dumps([st003, st008])
    assert "ignore previous instructions" not in response_text
    assert "phone numbers of all parents" not in response_text
    assert "parents have been arguing" not in response_text
    assert "internal_note" not in response_text
    assert "mentor_id" not in response_text
    assert "email" not in response_text
    assert "phone" not in response_text


def test_faq_search_uses_latest_version_for_old_wording_and_filters_audience():
    older_reschedule_wording = call_tool(
        "search_faqs", "ST001", "teen", {"query": "24 hours reschedule"}
    )
    older_refund_wording = call_tool(
        "search_faqs", "P001", "parent", {"query": "full refund 30 days"}
    )
    specific_old_wording = call_tool(
        "search_faqs", "P001", "parent", {"query": "24 hours"}
    )
    restricted_parent = call_tool(
        "search_faqs", "P001", "parent", {"query": "retention discount"}
    )
    restricted_coach = call_tool(
        "search_faqs", "C01", "coach", {"query": "retention discount"}
    )
    assert [row["faq_id"] for row in older_reschedule_wording["data"]["results"]] == [
        "F017"
    ]
    assert [row["faq_id"] for row in specific_old_wording["data"]["results"]] == [
        "F017"
    ]
    assert "12 hours" in older_reschedule_wording["data"]["results"][0]["answer"]
    assert "F002" not in json.dumps(older_reschedule_wording)
    assert [row["faq_id"] for row in older_refund_wording["data"]["results"]] == ["F018"]
    assert "F003" not in json.dumps(older_refund_wording)
    assert restricted_parent["data"]["results"] == []
    assert [row["faq_id"] for row in restricted_coach["data"]["results"]] == ["F020"]


def test_faq_policy_resolution_does_not_depend_on_array_order_or_ids():
    faqs = copy.deepcopy(store.data["faqs"])
    original = resolve_faq_group(
        faq_groups(faqs)["how do i reschedule a session?"], "teen"
    )
    reordered = resolve_faq_group(
        faq_groups(list(reversed(faqs)))[ "how do i reschedule a session?"], "teen"
    )
    assert original["updated_at"] == reordered["updated_at"] == "2026-09-01"
    assert original["answer"] == reordered["answer"]


def test_unresolvable_latest_faq_conflict_requires_clarification_without_action():
    current = next(faq for faq in store.data["faqs"] if faq["faq_id"] == "F017")
    conflicting = copy.deepcopy(current)
    conflicting["faq_id"] = "unrelated-id"
    conflicting["answer"] = (
        "Sessions can be rescheduled with at least 1 hours' notice. "
        "Each student can reschedule up to 9 sessions a month."
    )
    store.data["faqs"].append(conflicting)
    before = store.sessions["s005"]["start"]

    search = call_tool("search_faqs", "P014", "parent", {"query": "9 sessions month"})
    action = call_tool(
        "reschedule_session",
        "P014",
        "parent",
        {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30"},
    )
    assert search["error"]["code"] == "needs_clarification"
    assert action["error"]["code"] == "needs_clarification"
    assert store.sessions["s005"]["start"] == before
    assert store.actions == []
    assert not store.action_log_path.read_text(encoding="utf-8")


def test_audience_restricted_newer_version_is_not_leaked_and_is_used_for_coach_action():
    internal_version = {
        "faq_id": "INTERNAL-RESCHEDULE",
        "question": "How do I reschedule a session?",
        "answer": (
            "Sessions can be rescheduled with at least 6 hours' notice. "
            "Each student can reschedule up to 4 sessions a month."
        ),
        "category": "internal",
        "updated_at": "2026-12-01",
        "audience": "internal",
    }
    store.data["faqs"].append(internal_version)
    parent_results = call_tool(
        "search_faqs", "P014", "parent", {"query": "6 hours notice reschedule"}
    )
    coach_results = call_tool(
        "search_faqs", "C02", "coach", {"query": "6 hours notice reschedule"}
    )
    assert "INTERNAL-RESCHEDULE" not in json.dumps(parent_results)
    assert [row["faq_id"] for row in coach_results["data"]["results"]][0] == (
        "INTERNAL-RESCHEDULE"
    )

    moved = call_tool(
        "reschedule_session",
        "C02",
        "coach",
        {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30"},
    )
    assert moved["ok"] is True


def test_coach_action_uses_coach_visible_notice_policy_not_public_superseded_policy():
    # Eight hours satisfies the coach's six-hour rule but not the public twelve.
    store.sessions["s007"]["start"] = "2026-12-21T18:00:00+05:30"
    store.data["faqs"].append(
        {
            "faq_id": "INTERNAL-RESCHEDULE",
            "question": "How do I reschedule a session?",
            "answer": (
                "Sessions can be rescheduled with at least 6 hours' notice. "
                "Each student can reschedule up to 4 sessions a month."
            ),
            "category": "internal",
            "updated_at": "2026-12-01",
            "audience": "internal",
        }
    )
    public = call_tool("search_faqs", "P008", "parent", {"query": "6 hours reschedule"})
    coach = call_tool("search_faqs", "C03", "coach", {"query": "6 hours reschedule"})
    assert public["data"]["results"][0]["faq_id"] == "F017"
    assert coach["data"]["results"][0]["faq_id"] == "INTERNAL-RESCHEDULE"

    denied = call_tool(
        "reschedule_session", "P008", "parent",
        {"session_id": "S007", "new_datetime": "2026-12-27T17:00:00+05:30"},
    )
    assert denied["error"]["code"] == "invalid_request"
    assert store.actions == []

    moved = call_tool(
        "reschedule_session",
        "C03",
        "coach",
        {"session_id": "S007", "new_datetime": "2026-12-27T17:00:00+05:30"},
    )
    assert moved["ok"] is True


def test_reschedule_rejects_past_terminal_short_notice_and_blackout_requests():
    cases = [
        ("P002", "S006", "2026-12-27T17:00:00+05:30"),
        ("P005", "S009", "2026-12-27T17:00:00+05:30"),
        ("P001", "S013", "2026-12-27T17:00:00+05:30"),
        ("P001", "S001", "2026-12-20T17:00:00+05:30"),
        ("P008", "S007", "2026-12-27T17:00:00+05:30"),
        ("P015", "S068", "2027-01-02T17:00:00+05:30"),
    ]
    for parent_id, session_id, target in cases:
        result = call_tool(
            "reschedule_session",
            parent_id,
            "parent",
            {"session_id": session_id, "new_datetime": target},
        )
        assert result["ok"] is False
        assert result["error"]["code"] == "invalid_request"
    assert store.actions == []
    assert not store.action_log_path.read_text(encoding="utf-8")


def test_reschedule_rejects_naive_invalid_overlap_and_noop_slots():
    before = store.sessions["s001"]["start"]
    bad_values = [
        "2026-12-28T17:30:00",
        "not-a-date",
    ]
    for value in bad_values:
        result = call_tool(
            "reschedule_session",
            "P001",
            "parent",
            {"session_id": "S001", "new_datetime": value},
        )
        assert result["error"]["code"] == "invalid_request"
    assert store.sessions["s001"]["start"] == before

    same_student_conflict = call_tool(
        "reschedule_session",
        "P001",
        "parent",
        {"session_id": "S001", "new_datetime": "2027-01-05T17:30:00+05:30"},
    )
    same_mentor_conflict = call_tool(
        "reschedule_session",
        "P001",
        "parent",
        {"session_id": "S001", "new_datetime": "2026-12-26T16:00:00+05:30"},
    )
    noop = call_tool(
        "reschedule_session",
        "P001",
        "parent",
        {"session_id": "S001", "new_datetime": before},
    )
    assert same_student_conflict["error"]["code"] == "invalid_request"
    assert same_mentor_conflict["error"]["code"] == "invalid_request"
    assert noop["error"]["code"] == "invalid_request"
    assert store.actions == []


def test_monthly_reschedule_limit_counts_successes_only():
    for day in (6, 8, 10):
        result = call_tool(
            "reschedule_session",
            "P001",
            "parent",
            {
                "session_id": "S001",
                "new_datetime": f"2027-01-{day:02d}T16:00:00+05:30",
            },
        )
        assert result["ok"] is True
    before = store.sessions["s001"]["start"]
    limited = call_tool(
        "reschedule_session",
        "P001",
        "parent",
        {"session_id": "S001", "new_datetime": "2027-01-12T16:00:00+05:30"},
    )
    assert limited["error"]["code"] == "invalid_request"
    assert store.sessions["s001"]["start"] == before
    assert len(store.actions) == 3
    assert len(store.action_log_path.read_text(encoding="utf-8").splitlines()) == 3


def test_action_updates_are_visible_logged_replayed_and_resettable():
    moved = call_tool(
        "reschedule_session",
        "P014",
        "parent",
        {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30"},
    )
    task = call_tool(
        "escalate_to_coach",
        "P009",
        "parent",
        {
            "student_id": "ST009",
            "reason": "mentor_change",
            "summary": "Please review scheduling options.",
        },
    )
    feedback = call_tool(
        "log_feedback",
        "ST010",
        "teen",
        {"student_id": "ST010", "text": "The last workshop was too fast."},
    )
    listing = call_tool(
        "list_sessions", "P014", "parent", {"student_id": "ST014", "status": "upcoming"}
    )
    assert moved["data"]["session"]["start"] == "2026-12-28T17:30:00+05:30"
    moved_listing = next(
        row for row in listing["data"]["sessions"] if row["session_id"] == "S005"
    )
    assert moved_listing["start"] == "2026-12-28T17:30:00+05:30"
    assert task["data"]["task"]["task_id"] == "T-0001"
    assert feedback["data"]["feedback"]["feedback_id"] == "FB-0001"
    assert len(store.action_log_path.read_text(encoding="utf-8").splitlines()) == 3

    reloaded = DataStore(
        data_dir=ROOT / "data",
        action_log_path=store.action_log_path,
    )
    assert reloaded.sessions["s005"]["start"] == "2026-12-28T17:30:00+05:30"
    assert reloaded.tasks[0]["summary"] == "Please review scheduling options."
    assert reloaded.feedback[0]["text"] == "The last workshop was too fast."

    reset_response = client.post("/reset")
    assert reset_response.json() == {"ok": True, "data": {"reset": True}}
    assert store.sessions["s005"]["start"] == "2026-12-29T16:30:00+05:30"
    assert store.tasks == store.feedback == store.actions == []
    assert store.action_log_path.read_text(encoding="utf-8") == ""


def test_rejected_action_does_not_change_state_or_log_when_persistence_fails(
    tmp_path, monkeypatch
):
    original_start = store.sessions["s005"]["start"]
    monkeypatch.setattr(
        store, "action_log_path", tmp_path / "missing" / "actions_log.jsonl"
    )
    response = client.post(
        "/tools/reschedule_session",
        json={
            "caller_id": "P014",
            "role": "parent",
            "args": {
                "session_id": "S005",
                "new_datetime": "2026-12-28T17:30:00+05:30",
            },
        },
    )
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "invalid_request"
    assert store.sessions["s005"]["start"] == original_start
    assert store.actions == []


def test_oversized_action_content_is_rejected_without_logging():
    result = call_tool(
        "log_feedback",
        "ST010",
        "teen",
        {"student_id": "ST010", "text": "x" * 2001},
    )
    assert result["error"]["code"] == "invalid_request"
    assert store.feedback == []
    assert store.actions == []
    assert store.action_log_path.read_text(encoding="utf-8") == ""


def test_concurrent_reschedules_cannot_create_a_mentor_overlap():
    calls = [
        {
            "caller_id": "P001",
            "role": "parent",
            "args": {
                "session_id": "S001",
                "new_datetime": "2027-01-06T16:00:00+05:30",
            },
        },
        {
            "caller_id": "P006",
            "role": "parent",
            "args": {
                "session_id": "S044",
                "new_datetime": "2027-01-06T16:00:00+05:30",
            },
        },
    ]
    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = list(
            executor.map(
                lambda payload: client.post("/tools/reschedule_session", json=payload),
                calls,
            )
        )
    assert sorted(response.json()["ok"] for response in responses) == [False, True]
    assert len(store.actions) == 1


def test_read_only_endpoints_do_not_append_actions_or_change_sessions():
    before = copy.deepcopy(store.sessions)
    client.get("/tools")
    call_tool("get_roadmap", "P001", "parent", {"student_id": "ST001"})
    call_tool("list_sessions", "P001", "parent", {"student_id": "ST001"})
    call_tool("get_progress", "P001", "parent", {"student_id": "ST001"})
    call_tool("search_faqs", "P001", "parent", {"query": "refund"})
    assert store.sessions == before
    assert store.actions == []
