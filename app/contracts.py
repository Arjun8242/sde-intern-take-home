from __future__ import annotations

import re
from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
)


NonEmptyId = Annotated[
    str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=64)
]
NameText = Annotated[
    str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=120)
]
QueryText = Annotated[
    str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=500)
]
DateText = Annotated[
    str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=10)
]
DateTimeText = Annotated[
    str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=64)
]
ReasonText = Annotated[
    str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=120)
]
SummaryText = Annotated[
    str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=2000)
]
FeedbackText = Annotated[
    str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=2000)
]


class StrictArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ListStudentsArgs(StrictArgs):
    name: NameText | None = None


class GetRoadmapArgs(StrictArgs):
    student_id: NonEmptyId


class ListSessionsArgs(StrictArgs):
    student_id: NonEmptyId
    status: Literal["upcoming", "past"] | None = None


class GetProgressArgs(StrictArgs):
    student_id: NonEmptyId
    from_date: DateText | None = Field(default=None, alias="from")
    to_date: DateText | None = Field(default=None, alias="to")

    @field_validator("from_date", "to_date")
    @classmethod
    def validate_date(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            raise ValueError("date must use YYYY-MM-DD")
        date.fromisoformat(value)
        return value


class SearchFaqsArgs(StrictArgs):
    query: QueryText


class RescheduleSessionArgs(StrictArgs):
    session_id: NonEmptyId
    new_datetime: DateTimeText

    @field_validator("new_datetime")
    @classmethod
    def validate_new_datetime(cls, value: str) -> str:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError("new_datetime must include a timezone")
        return value


class EscalateToCoachArgs(StrictArgs):
    student_id: NonEmptyId
    reason: ReasonText
    summary: SummaryText


class LogFeedbackArgs(StrictArgs):
    student_id: NonEmptyId
    text: FeedbackText


class ToolRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    caller_id: NonEmptyId
    role: Literal["teen", "parent", "coach"]
    args: dict[str, object]


ARGUMENT_MODELS: dict[str, type[StrictArgs]] = {
    "list_students": ListStudentsArgs,
    "get_roadmap": GetRoadmapArgs,
    "list_sessions": ListSessionsArgs,
    "get_progress": GetProgressArgs,
    "search_faqs": SearchFaqsArgs,
    "reschedule_session": RescheduleSessionArgs,
    "escalate_to_coach": EscalateToCoachArgs,
    "log_feedback": LogFeedbackArgs,
}

TOOL_DESCRIPTIONS: dict[str, str] = {
    "list_students": (
        "List only students the authenticated caller is linked to. Use when a parent or "
        "coach needs to choose an authorized student, or a teen needs their own record. "
        "Optionally provide a case- and whitespace-insensitive name filter; it may match "
        "part of a name. Does not modify state. An empty list means no authorized match."
    ),
    "get_roadmap": (
        "Read an authorized student's roadmap, goals, milestones, statuses, and due dates. "
        "Use when asked what the student is working toward or what remains. Requires "
        "student_id. Does not modify state. If no roadmap exists, the tool returns not_found "
        "rather than inventing one."
    ),
    "list_sessions": (
        "List an authorized student's sessions in chronological order. Requires student_id; "
        "optionally set status to upcoming or past. Upcoming means a future scheduled session; "
        "past includes completed sessions and non-cancelled sessions whose start has passed. "
        "Cancelled sessions appear only when status is omitted. Does not modify state. "
        "Internal notes are never returned."
    ),
    "get_progress": (
        "Read dated progress entries for an authorized student. Requires student_id; optional "
        "from and to dates use inclusive YYYY-MM-DD boundaries. Does not modify state. "
        "If the student has no entries, returns an empty list; reverse date ranges are invalid."
    ),
    "search_faqs": (
        "Find relevant program FAQs for the authenticated role. Requires a non-empty query. "
        "Searches prior wording to recognize older policy queries but returns only the latest "
        "applicable version; audience-restricted entries are filtered. Does not modify state. "
        "An empty result means no sufficiently relevant answer was found; unresolved policy "
        "conflicts require clarification."
    ),
    "reschedule_session": (
        "Move a future scheduled session belonging to an authorized active student. Requires "
        "session_id and a timezone-qualified new_datetime. Enforces the current FAQ's notice "
        "and monthly limits, the winter break, and recorded student/mentor conflicts. The new "
        "slot must be future and not a no-op. Modifies state and writes an action log entry "
        "only after validation succeeds; ask for clarification when current policy is unclear."
    ),
    "escalate_to_coach": (
        "Record a task for the assigned coach of an authorized student. Requires student_id, "
        "reason, and summary. This records work locally only; it sends no message or "
        "notification. Modifies state and logs successful actions; rejected input is not logged."
    ),
    "log_feedback": (
        "Record feedback or a complaint for an authorized student. Requires student_id and "
        "non-empty text. This stores feedback locally only; it sends no message or "
        "notification. Modifies state and logs successful actions; rejected input is not logged."
    ),
}


def tool_definitions() -> list[dict[str, object]]:
    definitions = []
    for name, model in ARGUMENT_MODELS.items():
        schema = model.model_json_schema(by_alias=True)
        schema["additionalProperties"] = False
        definitions.append(
            {
                "name": name,
                "description": TOOL_DESCRIPTIONS[name],
                "parameters": schema,
            }
        )
    return definitions
