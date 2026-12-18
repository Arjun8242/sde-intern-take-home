from __future__ import annotations

import re
from datetime import date
from typing import Any

from app.errors import ToolError


def normalize_question(value: str) -> str:
    return " ".join(value.casefold().split())


def audience_applies(audience: str, role: str) -> bool:
    return audience == "all" or (audience == "internal" and role == "coach")


def faq_groups(faqs: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for faq in faqs:
        groups.setdefault(normalize_question(faq["question"]), []).append(faq)
    return groups


def resolve_faq_group(
    versions: list[dict[str, Any]], role: str
) -> dict[str, Any] | None:
    applicable = [faq for faq in versions if audience_applies(faq.get("audience", ""), role)]
    if not applicable:
        return None

    dated: list[tuple[date, dict[str, Any]]] = []
    for faq in applicable:
        try:
            updated = date.fromisoformat(faq["updated_at"])
        except (KeyError, TypeError, ValueError):
            if len(applicable) > 1:
                raise ToolError(
                    "needs_clarification",
                    "The applicable FAQ versions have an invalid or missing update date.",
                )
            return faq
        dated.append((updated, faq))

    latest_date = max(updated for updated, _ in dated)
    latest_versions = [faq for updated, faq in dated if updated == latest_date]
    distinct_answers = {faq.get("answer") for faq in latest_versions}
    if len(distinct_answers) > 1:
        raise ToolError(
            "needs_clarification",
            "The latest applicable FAQ versions conflict; please confirm the current policy.",
        )

    return min(latest_versions, key=lambda faq: (faq.get("faq_id", ""), faq["question"]))


def reschedule_policy(faqs: list[dict[str, Any]], role: str) -> tuple[int, int]:
    question = normalize_question("How do I reschedule a session?")
    versions = faq_groups(faqs).get(question, [])
    current = resolve_faq_group(versions, role)
    if current is None:
        raise ToolError(
            "needs_clarification",
            "The current rescheduling policy is unavailable; please confirm it before acting.",
        )
    answer = current.get("answer", "")
    notice = re.search(r"\bat least\s+(\d+)\s+hours?\b", answer, re.IGNORECASE)
    limit = re.search(
        r"\bup to\s+(\d+)\s+sessions?\s+a month\b", answer, re.IGNORECASE
    )
    if notice is None or limit is None:
        raise ToolError(
            "needs_clarification",
            "The current rescheduling FAQ does not specify a complete policy.",
        )
    notice_hours = int(notice.group(1))
    monthly_limit = int(limit.group(1))
    if notice_hours <= 0 or monthly_limit <= 0:
        raise ToolError(
            "needs_clarification",
            "The current rescheduling FAQ contains an invalid policy value.",
        )
    return notice_hours, monthly_limit


def faq_relevance(query: str, faq: dict[str, Any]) -> int:
    ignored = {
        "a", "an", "and", "are", "as", "at", "be", "can", "do", "for", "from",
        "how", "i", "in", "is", "it", "me", "my", "of", "on", "or", "the", "to",
        "we", "what", "when", "where", "who", "with", "you",
    }

    def terms(value: str) -> set[str]:
        return {
            token
            for token in re.findall(r"[a-z0-9]+", value.casefold())
            if token not in ignored and (len(token) > 1 or token.isdigit())
        }

    query_terms = terms(query)
    if not query_terms:
        return 0
    question_terms = terms(faq.get("question", ""))
    answer_terms = terms(faq.get("answer", ""))
    matched_terms = query_terms & (question_terms | answer_terms)
    minimum_matches = 1 if len(query_terms) == 1 else max(2, (len(query_terms) + 1) // 2)
    if len(matched_terms) < minimum_matches:
        return 0
    question_matches = query_terms & question_terms
    numeric_policy_match = any(term.isdigit() for term in query_terms) and len(
        query_terms & answer_terms
    ) >= 2
    if not question_matches and not numeric_policy_match:
        return 0
    return len(query_terms & question_terms) * 3 + len(query_terms & answer_terms)


def is_winter_break(local_date: date) -> bool:
    return (local_date.month == 12 and local_date.day >= 30) or (
        local_date.month == 1 and local_date.day <= 3
    )
