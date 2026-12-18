from __future__ import annotations

import copy
import json
import os
import threading
from datetime import datetime
from pathlib import Path
from typing import Any


class ActionPersistenceError(Exception):
    pass


class DataStore:
    def __init__(self, data_dir: Path | None = None, action_log_path: Path | None = None):
        self.data_dir = data_dir or Path(__file__).resolve().parents[1] / "data"
        self.action_log_path = action_log_path or self.data_dir.parent / "actions_log.jsonl"
        self.lock = threading.RLock()
        self.data = self._load_source_data()
        self._original_data = copy.deepcopy(self.data)
        self.now = datetime.fromisoformat(self.data["meta"]["now"])
        if self.now.tzinfo is None or self.now.utcoffset() is None:
            raise ValueError("meta.json now must include a timezone")
        self._original_sessions, self._ambiguous_sessions = self._index_sessions(
            self.data["sessions"]
        )
        self.sessions = copy.deepcopy(self._original_sessions)
        self.ambiguous_sessions = copy.deepcopy(self._ambiguous_sessions)
        self.actions: list[dict[str, Any]] = []
        self.tasks: list[dict[str, Any]] = []
        self.feedback: list[dict[str, Any]] = []
        self._replay_action_log()

    def _load_source_data(self) -> dict[str, Any]:
        filenames = (
            "students",
            "parents",
            "coaches",
            "roadmaps",
            "sessions",
            "progress_logs",
            "faqs",
            "meta",
        )
        return {
            name: json.loads((self.data_dir / f"{name}.json").read_text(encoding="utf-8"))
            for name in filenames
        }

    @staticmethod
    def _index_sessions(
        rows: list[dict[str, Any]],
    ) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
        by_id: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            by_id.setdefault(row["session_id"].casefold(), []).append(row)

        unique: dict[str, dict[str, Any]] = {}
        ambiguous: list[dict[str, Any]] = []
        for key, duplicates in by_id.items():
            serialized = {json.dumps(row, sort_keys=True) for row in duplicates}
            if len(serialized) > 1:
                ambiguous.extend(copy.deepcopy(duplicates))
            else:
                unique[key] = copy.deepcopy(duplicates[0])
        return unique, ambiguous

    def _replay_action_log(self) -> None:
        if not self.action_log_path.exists():
            return
        for line_number, line in enumerate(
            self.action_log_path.read_text(encoding="utf-8").splitlines(), start=1
        ):
            if not line.strip():
                raise ValueError(f"actions_log.jsonl contains an empty line at {line_number}")
            event = json.loads(line)
            if not isinstance(event, dict) or event.get("tool") not in {
                "reschedule_session",
                "escalate_to_coach",
                "log_feedback",
            }:
                raise ValueError(f"actions_log.jsonl contains an invalid event at {line_number}")
            self._apply_action(event)
            self.actions.append(event)

    def _apply_action(self, event: dict[str, Any]) -> None:
        tool = event["tool"]
        if tool == "reschedule_session":
            session_key = event["payload"]["session_id"].casefold()
            session = self.sessions.get(session_key)
            if session is None:
                raise ValueError("actions_log.jsonl refers to a missing session")
            session["start"] = event["payload"]["new_datetime"]
        elif tool == "escalate_to_coach":
            task = copy.deepcopy(event["result"]["task"])
            task["summary"] = event["payload"]["summary"]
            self.tasks.append(task)
        elif tool == "log_feedback":
            feedback = copy.deepcopy(event["result"]["feedback"])
            feedback["text"] = event["payload"]["text"]
            self.feedback.append(feedback)

    def commit_action(self, event: dict[str, Any]) -> None:
        line = json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n"
        try:
            with self.action_log_path.open("a+", encoding="utf-8", newline="\n") as log:
                log.seek(0, os.SEEK_END)
                initial_size = log.tell()
                try:
                    log.write(line)
                    log.flush()
                    os.fsync(log.fileno())
                except OSError:
                    log.seek(initial_size)
                    log.truncate()
                    log.flush()
                    os.fsync(log.fileno())
                    raise
        except OSError as exc:
            raise ActionPersistenceError("The action could not be recorded.") from exc

        self._apply_action(event)
        self.actions.append(copy.deepcopy(event))

    def next_identifier(self, prefix: str, field: str, collection: list[dict[str, Any]]) -> str:
        existing = {
            record.get(field)
            for record in collection
            if isinstance(record.get(field), str)
        }
        number = 1
        while f"{prefix}{number:04d}" in existing:
            number += 1
        return f"{prefix}{number:04d}"

    def reschedules_in_current_month(self, student_id: str) -> int:
        month = (self.now.year, self.now.month)
        count = 0
        for event in self.actions:
            if event.get("tool") != "reschedule_session":
                continue
            if event.get("payload", {}).get("student_id", "").casefold() != student_id.casefold():
                continue
            timestamp = datetime.fromisoformat(event["created_at"])
            if (timestamp.year, timestamp.month) == month:
                count += 1
        return count

    def reset(self) -> None:
        with self.lock:
            temporary_path = self.action_log_path.with_name(
                f".{self.action_log_path.name}.tmp"
            )
            try:
                with temporary_path.open("w", encoding="utf-8", newline="\n") as temporary:
                    temporary.flush()
                    os.fsync(temporary.fileno())
                os.replace(temporary_path, self.action_log_path)
            except OSError as exc:
                if temporary_path.exists():
                    temporary_path.unlink()
                raise ActionPersistenceError("The service could not be reset.") from exc
            self.data = copy.deepcopy(self._original_data)
            self.now = datetime.fromisoformat(self.data["meta"]["now"])
            self.sessions = copy.deepcopy(self._original_sessions)
            self.ambiguous_sessions = copy.deepcopy(self._ambiguous_sessions)
            self.actions.clear()
            self.tasks.clear()
            self.feedback.clear()


store = DataStore()
