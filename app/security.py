from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.errors import ToolError


@dataclass(frozen=True)
class Caller:
    caller_id: str
    role: str
    student_ids: frozenset[str]


def normalize_id(value: str) -> str:
    return value.strip().casefold()


def authenticate(data: dict[str, Any], caller_id: str, role: str) -> Caller:
    students = {normalize_id(row["student_id"]): row for row in data["students"]}
    parents = {normalize_id(row["parent_id"]): row for row in data["parents"]}
    coaches = {normalize_id(row["coach_id"]): row for row in data["coaches"]}
    caller_key = normalize_id(caller_id)

    if role == "teen":
        student = students.get(caller_key)
        if student is None:
            raise ToolError("forbidden", "Caller identity is not authorized for this role.")
        student_ids = {student["student_id"]}
        canonical = student["student_id"]
    elif role == "parent":
        parent = parents.get(caller_key)
        if parent is None:
            raise ToolError("forbidden", "Caller identity is not authorized for this role.")
        canonical = parent["parent_id"]
        linked_by_parent = {normalize_id(value) for value in parent.get("student_ids", [])}
        linked_by_student = {
            key
            for key, student in students.items()
            if any(normalize_id(value) == caller_key for value in student.get("parent_ids", []))
        }
        student_ids = {
            students[key]["student_id"]
            for key in linked_by_parent & linked_by_student
            if key in students
        }
    elif role == "coach":
        coach = coaches.get(caller_key)
        if coach is None:
            raise ToolError("forbidden", "Caller identity is not authorized for this role.")
        canonical = coach["coach_id"]
        linked_by_coach = {normalize_id(value) for value in coach.get("student_ids", [])}
        linked_by_student = {
            key
            for key, student in students.items()
            if normalize_id(student.get("coach_id") or "") == caller_key
        }
        student_ids = {
            students[key]["student_id"]
            for key in linked_by_coach & linked_by_student
            if key in students
        }
    else:
        raise ToolError("invalid_request", "Role must be teen, parent, or coach.")

    return Caller(
        caller_id=canonical,
        role=role,
        student_ids=frozenset(student_ids),
    )


def authorized_student(data: dict[str, Any], caller: Caller, student_id: str) -> dict[str, Any]:
    key = normalize_id(student_id)
    student = next(
        (row for row in data["students"] if normalize_id(row["student_id"]) == key),
        None,
    )
    if student is None or student["student_id"] not in caller.student_ids:
        raise ToolError("forbidden", "You are not authorized to access this student.")
    return student


def safe_student(student: dict[str, Any]) -> dict[str, Any]:
    return {
        "student_id": student["student_id"],
        "name": " ".join(student["name"].split()),
        "grade": student["grade"],
        "coach_id": student["coach_id"],
        "status": student["status"],
    }


def safe_roadmap(roadmap: dict[str, Any]) -> dict[str, Any]:
    return {
        "student_id": roadmap["student_id"],
        "updated_at": roadmap["updated_at"],
        "goals": [
            {
                "goal_id": goal["goal_id"],
                "title": goal["title"],
                "milestones": [
                    {
                        "milestone_id": milestone["milestone_id"],
                        "title": milestone["title"],
                        "status": milestone["status"],
                        "due_date": milestone["due_date"],
                    }
                    for milestone in goal["milestones"]
                ],
            }
            for goal in roadmap["goals"]
        ],
    }


def safe_session(session: dict[str, Any], start: str, status: str) -> dict[str, Any]:
    summary = session.get("summary_for_family")
    return {
        "session_id": session["session_id"],
        "student_id": session["student_id"],
        "type": session["type"],
        "mentor_name": session["mentor_name"],
        "start": start,
        "duration_min": session["duration_min"],
        "status": status,
        "summary": summary if isinstance(summary, str) and summary.strip() else None,
    }


def safe_progress_entry(entry: dict[str, Any], student_id: str, date_value: str) -> dict[str, Any]:
    return {
        "log_id": entry["log_id"],
        "student_id": student_id,
        "date": date_value,
        "text": entry["text"],
    }
