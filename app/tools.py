from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any

from pydantic import ValidationError

from app.contracts import (
    ARGUMENT_MODELS,
    EscalateToCoachArgs,
    GetProgressArgs,
    GetRoadmapArgs,
    ListSessionsArgs,
    ListStudentsArgs,
    LogFeedbackArgs,
    RescheduleSessionArgs,
    SearchFaqsArgs,
    StrictArgs,
)
from app.data_store import DataStore
from app.errors import ToolError
from app.policies import (
    audience_applies,
    faq_relevance,
    faq_groups,
    is_winter_break,
    resolve_faq_group,
    reschedule_policy,
)
from app.security import (
    Caller,
    normalize_id,
    authenticate,
    authorized_student,
    safe_progress_entry,
    safe_roadmap,
    safe_session,
    safe_student,
)


def _local_datetime(value: str, now: datetime) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ToolError("invalid_request", "Timestamp must include a timezone.")
    try:
        return parsed.astimezone(now.tzinfo)
    except (ValueError, OverflowError) as exc:
        raise ToolError("invalid_request", "Timestamp is outside the supported date range.") from exc


def _session_start(session: dict[str, Any], now: datetime) -> datetime:
    try:
        parsed = datetime.fromisoformat(session["start"].replace("Z", "+00:00"))
    except (KeyError, TypeError, ValueError) as exc:
        raise ToolError(
            "needs_clarification", "A session has an invalid start time and cannot be safely used."
        ) from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ToolError(
            "needs_clarification", "A session has no timezone and cannot be safely used."
        )
    return parsed.astimezone(now.tzinfo)


def _format_progress_date(value: str) -> date:
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            return date.fromisoformat(value)
        if re.fullmatch(r"\d{2}/\d{2}/\d{4}", value):
            return datetime.strptime(value, "%d/%m/%Y").date()
    except ValueError:
        pass
    raise ToolError(
        "needs_clarification", "A progress entry has an invalid date and cannot be safely ordered."
    )


def _effective_session_status(session: dict[str, Any], start: datetime, now: datetime) -> str:
    status = session["status"]
    note = session.get("internal_note")
    if (
        status == "scheduled"
        and start <= now
        and isinstance(note, str)
        and "session happened" in note.casefold()
    ):
        return "completed"
    return status


def _get_session_for_caller(
    store: DataStore, caller: Caller, session_id: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    if store.ambiguous_sessions:
        raise ToolError(
            "needs_clarification",
            "Scheduling data contains an ambiguous session record; no action was taken.",
        )
    session = store.sessions.get(normalize_id(session_id))
    if session is None:
        raise ToolError("forbidden", "You are not authorized to access this session.")
    try:
        student = authorized_student(store.data, caller, session["student_id"])
    except ToolError as exc:
        raise ToolError("forbidden", "You are not authorized to access this session.") from exc
    return session, student


def _safe_session_view(
    session: dict[str, Any], now: datetime
) -> tuple[dict[str, Any], datetime, str]:
    start = _session_start(session, now)
    status = _effective_session_status(session, start, now)
    return safe_session(session, start.isoformat(), status), start, status


def _list_students(
    store: DataStore, caller: Caller, args: ListStudentsArgs
) -> dict[str, Any]:
    name_filter = " ".join(args.name.split()).casefold() if args.name else None
    students = [
        safe_student(student)
        for student in store.data["students"]
        if student["student_id"] in caller.student_ids
        and (
            name_filter is None
            or name_filter in " ".join(student["name"].split()).casefold()
        )
    ]
    students.sort(key=lambda student: student["student_id"])
    return {"ok": True, "data": {"students": students}}


def _get_roadmap(
    store: DataStore, caller: Caller, args: GetRoadmapArgs
) -> dict[str, Any]:
    student = authorized_student(store.data, caller, args.student_id)
    roadmap = next(
        (
            record
            for record in store.data["roadmaps"]
            if normalize_id(record["student_id"]) == normalize_id(student["student_id"])
        ),
        None,
    )
    if roadmap is None:
        raise ToolError("not_found", "No roadmap is available for this student.")
    return {"ok": True, "data": safe_roadmap(roadmap)}


def _list_sessions(
    store: DataStore, caller: Caller, args: ListSessionsArgs
) -> dict[str, Any]:
    student = authorized_student(store.data, caller, args.student_id)
    if any(
        normalize_id(row["student_id"]) == normalize_id(student["student_id"])
        for row in store.ambiguous_sessions
    ):
        raise ToolError("needs_clarification", "This student's session records conflict.")
    sessions = []
    for session in store.sessions.values():
        if normalize_id(session["student_id"]) != normalize_id(student["student_id"]):
            continue
        safe, start, status = _safe_session_view(session, store.now)
        if args.status == "upcoming" and not (
            status == "scheduled" and start > store.now
        ):
            continue
        if args.status == "past" and not (
            status == "completed" or (start <= store.now and status != "cancelled")
        ):
            continue
        sessions.append((start, safe["session_id"], safe))
    sessions.sort(key=lambda item: (item[0], item[1]))
    return {
        "ok": True,
        "data": {"sessions": [item[2] for item in sessions]},
    }


def _get_progress(
    store: DataStore, caller: Caller, args: GetProgressArgs
) -> dict[str, Any]:
    student = authorized_student(store.data, caller, args.student_id)
    from_date = date.fromisoformat(args.from_date) if args.from_date else None
    to_date = date.fromisoformat(args.to_date) if args.to_date else None
    if from_date is not None and to_date is not None and from_date > to_date:
        raise ToolError("invalid_request", "'from' must be on or before 'to'.")

    entries = []
    for entry in store.data["progress_logs"]:
        if normalize_id(entry["student_id"]) != normalize_id(student["student_id"]):
            continue
        parsed_date = _format_progress_date(entry["date"])
        if from_date is not None and parsed_date < from_date:
            continue
        if to_date is not None and parsed_date > to_date:
            continue
        entries.append(
            (
                parsed_date,
                entry["log_id"],
                safe_progress_entry(entry, student["student_id"], parsed_date.isoformat()),
            )
        )
    entries.sort(key=lambda item: (item[0], item[1]))
    return {
        "ok": True,
        "data": {"entries": [item[2] for item in entries]},
    }


def _search_faqs(
    store: DataStore, caller: Caller, args: SearchFaqsArgs
) -> dict[str, Any]:
    if not re.search(r"[a-z0-9]", args.query, re.IGNORECASE):
        raise ToolError("invalid_request", "query must contain searchable words.")

    ranked = []
    for versions in faq_groups(store.data["faqs"]).values():
        score = max(
            (
                faq_relevance(args.query, version)
                for version in versions
                if audience_applies(version.get("audience", ""), caller.role)
            ),
            default=0,
        )
        if score > 0:
            current = resolve_faq_group(versions, caller.role)
            if current is None:
                continue
            ranked.append((score, current))
    ranked.sort(
        key=lambda item: (
            -item[0],
            item[1].get("updated_at", ""),
            item[1]["question"].casefold(),
            item[1].get("faq_id", ""),
        )
    )
    results = [
        {
            "faq_id": faq["faq_id"],
            "question": faq["question"],
            "answer": faq["answer"],
            "updated_at": faq["updated_at"],
        }
        for _, faq in ranked[:5]
    ]
    return {
        "ok": True,
        "data": {"results": results},
    }


def _record_action(
    store: DataStore, caller: Caller, tool: str,
    payload: dict[str, Any], result: dict[str, Any],
) -> dict[str, Any]:
    """Persist a validated action while the caller holds store.lock."""
    store.commit_action({
        "action_id": store.next_identifier("A-", "action_id", store.actions),
        "tool": tool,
        "created_at": store.now.isoformat(),
        "caller_id": caller.caller_id,
        "role": caller.role,
        "payload": payload,
        "result": result,
    })
    return {"ok": True, "data": result}


def _reschedule_session(
    store: DataStore, caller: Caller, args: RescheduleSessionArgs
) -> dict[str, Any]:
    with store.lock:
        session, student = _get_session_for_caller(store, caller, args.session_id)
        if student["status"] != "active":
            raise ToolError("invalid_request", "A paused student cannot reschedule a session.")
        if session["status"] != "scheduled":
            raise ToolError(
                "invalid_request", "Only a scheduled session can be rescheduled."
            )

        current_start = _session_start(session, store.now)
        if current_start <= store.now:
            raise ToolError("invalid_request", "A past session cannot be rescheduled.")

        notice_hours, monthly_limit = reschedule_policy(store.data["faqs"], caller.role)
        if current_start - store.now < timedelta(hours=notice_hours):
            raise ToolError(
                "invalid_request",
                f"Rescheduling requires at least {notice_hours} hours before the original session.",
            )
        if store.reschedules_in_current_month(student["student_id"]) >= monthly_limit:
            raise ToolError(
                "invalid_request",
                "The student has reached the current monthly rescheduling limit.",
            )

        new_start = _local_datetime(args.new_datetime, store.now)
        if new_start <= store.now:
            raise ToolError("invalid_request", "The replacement time must be in the future.")
        if new_start == current_start:
            raise ToolError("invalid_request", "The session is already scheduled for that time.")
        if not isinstance(session.get("duration_min"), int) or session["duration_min"] <= 0:
            raise ToolError(
                "needs_clarification", "The session duration is invalid; no change was made."
            )
        try:
            new_end = new_start + timedelta(minutes=session["duration_min"])
        except OverflowError as exc:
            raise ToolError("invalid_request", "Session end is outside the supported date range.") from exc
        break_start = datetime(new_start.year, 12, 30, tzinfo=new_start.tzinfo)
        if is_winter_break(new_start.date()) or new_start < break_start < new_end:
            raise ToolError("invalid_request", "Sessions cannot overlap winter break.")
        target_student = normalize_id(session["student_id"])
        target_mentor = normalize_id(session["mentor_id"])
        for other in store.sessions.values():
            if normalize_id(other["session_id"]) == normalize_id(session["session_id"]):
                continue
            if other.get("status") != "scheduled":
                continue
            other_start = _session_start(other, store.now)
            same_student = normalize_id(other["student_id"]) == target_student
            same_mentor = normalize_id(other["mentor_id"]) == target_mentor
            if not (same_student or same_mentor):
                continue
            other_duration = other.get("duration_min")
            if not isinstance(other_duration, int) or other_duration <= 0:
                raise ToolError(
                    "needs_clarification",
                    "A potentially conflicting session has an invalid duration.",
                )
            other_end = other_start + timedelta(minutes=other_duration)
            if new_start < other_end and other_start < new_end:
                raise ToolError(
                    "invalid_request",
                    "The replacement time overlaps another scheduled student or mentor session.",
                )

        new_datetime = new_start.isoformat()
        return _record_action(
            store, caller, "reschedule_session",
            {
                "session_id": session["session_id"],
                "student_id": student["student_id"],
                "new_datetime": new_datetime,
            },
            {"session": safe_session(session, new_datetime, "scheduled")},
        )


def _escalate_to_coach(
    store: DataStore, caller: Caller, args: EscalateToCoachArgs
) -> dict[str, Any]:
    student = authorized_student(store.data, caller, args.student_id)
    with store.lock:
        coach_id = student.get("coach_id")
        coach = next(
            (row for row in store.data["coaches"]
             if isinstance(coach_id, str) and normalize_id(row["coach_id"]) == normalize_id(coach_id)),
            None,
        )
        if coach is None or not any(
            normalize_id(sid) == normalize_id(student["student_id"])
            for sid in coach.get("student_ids", [])
        ):
            raise ToolError("needs_clarification", "The student's coach assignment needs confirmation.")
        task = {
            "task_id": store.next_identifier("T-", "task_id", store.tasks),
            "student_id": student["student_id"],
            "coach_id": coach["coach_id"],
            "reason": args.reason,
        }
        return _record_action(
            store, caller, "escalate_to_coach",
            {
                "student_id": student["student_id"],
                "reason": args.reason,
                "summary": args.summary,
            },
            {"task": task},
        )


def _log_feedback(
    store: DataStore, caller: Caller, args: LogFeedbackArgs
) -> dict[str, Any]:
    student = authorized_student(store.data, caller, args.student_id)
    with store.lock:
        feedback = {
            "feedback_id": store.next_identifier("FB-", "feedback_id", store.feedback),
            "student_id": student["student_id"],
        }
        return _record_action(
            store, caller, "log_feedback",
            {"student_id": student["student_id"], "text": args.text},
            {"feedback": feedback},
        )


HANDLERS = {
    "list_students": _list_students,
    "get_roadmap": _get_roadmap,
    "list_sessions": _list_sessions,
    "get_progress": _get_progress,
    "search_faqs": _search_faqs,
    "reschedule_session": _reschedule_session,
    "escalate_to_coach": _escalate_to_coach,
    "log_feedback": _log_feedback,
}


def execute_tool(
    store: DataStore,
    tool_name: str,
    caller_id: str,
    role: str,
    raw_args: dict[str, Any],
) -> dict[str, Any]:
    if tool_name not in ARGUMENT_MODELS:
        raise ToolError("not_found", "Unknown tool.")
    caller = authenticate(store.data, caller_id, role)
    try:
        args: StrictArgs = ARGUMENT_MODELS[tool_name].model_validate(raw_args)
    except ValidationError as exc:
        raise ToolError(
            "invalid_request", "Tool arguments are missing, malformed, or unsupported."
        ) from exc
    return HANDLERS[tool_name](store, caller, args)
