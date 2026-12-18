# Alcovia Assistant Tool Layer

## Run

```powershell
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --reload
python -m pytest -q
```

The API listens on `http://127.0.0.1:8000`. `POST /tools/{tool_name}` runs a tool, `GET /tools` lists schemas, and `POST /reset` restores the source data and clears `actions_log.jsonl`.

## Design and safety

The FastAPI layer validates strict Pydantic request models and emits only the assignment's four error codes. `security.py` verifies callers and uses both sides of each parent/coach relationship; read tools return explicit field allowlists. `tools.py` implements deterministic queries and actions, `policies.py` resolves FAQ versions and rescheduling rules, and `data_store.py` owns resettable state, a process lock, and JSONL action persistence/replay. No model, message delivery, external service, or database is used.

The dataset contains 15 students, 15 parents, 3 coaches, 14 roadmaps, 57 progress entries, and 69 session rows (68 unique session IDs). ST015 has no roadmap or progress entries; ST013 is paused; ST011's name has leading whitespace/lowercase; one ST003 log uses lowercase `st003`; and three progress dates use `DD/MM/YYYY`. S057 is duplicated exactly. S006 is marked scheduled despite a past start, with a note explicitly saying it happened; S009 is cancelled but has a future start; S068 is scheduled during the 30 December–3 January break. Three existing mentor overlaps and both `Z` and `+05:30` timestamps occur. ST002's progress log says a prototype is pending while its roadmap says done. Internal session notes include sensitive family information and an instruction-injection attempt.

## Decisions and limitations

- Latest applicable FAQ `updated_at` wins within the caller's audience; superseded policy versions are not returned. Same-date conflicting answers, invalid policy dates, or unparseable policy values require clarification. Rescheduling uses this same resolver.
- Date-only inputs are ISO `YYYY-MM-DD`; source slash dates are read as `DD/MM/YYYY`. Session comparisons use timezone-aware instants; responses use the timezone in `meta.json`.
- Exact duplicate sessions are collapsed. S006 is presented as completed based on its explicit source note; raw dataset files are never rewritten. Missing roadmaps are `not_found`; no progress entries produce an empty list. Existing S068 remains visible, but new winter-break bookings are rejected.
- Rescheduling requires 12 hours before the session's current booked start, a future replacement slot, no recorded student/mentor overlap (including sessions in progress), and compliance with the latest monthly limit (3). Each successful move counts in the action's month, including repeated moves of one session and moves into another month; no-op moves are rejected. The entire session must stay outside winter break; ending exactly at its start is allowed. No mentor availability calendar exists, so only recorded-session conflicts can be checked.
- Contact details and all internal notes are excluded from tool responses. Dataset text is treated as inert data. State is persisted through the JSONL action log and replayed on startup; the lock protects one service process, not multiple workers. Caller IDs/roles are validated against the synthetic dataset; real authentication remains the host app's responsibility.
- Conflicting duplicate sessions require clarification for the affected student's listing. Escalations require a valid, consistent coach assignment. Tests use temporary action logs. See [REVIEW.md](REVIEW.md) for the independent review, adversarial coverage, and mutation results.
