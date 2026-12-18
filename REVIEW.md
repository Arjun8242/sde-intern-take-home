# Independent review — pre-fix findings

What this change does: This review checks the entire local submission against ASSIGNMENT.md and all nine original JSON files. It adds independent HTTP adversarial tests, then makes targeted fixes. No remote operations or external notifications are authorized or needed.

This section was written **before production fixes**. Line references below describe the original reviewed files; the regression test names remain stable after edits. Existing uncommitted implementation and README changes were present when the review started.

## Baseline and independent contract

`python -m pytest -q`: **37 passed, 1 failed**, 5.39 seconds. The failure is an incorrect test expectation (finding 7), not a failure to enforce the policy.

First independent run, `python -m pytest tests/test_adversarial.py -q`: **223 passed, 10 failed**, 13.93 seconds. The failures reproduce six production defects, with multiple boundary inputs for some defects. Original assignment/data files were read before implementation review.

| Surface | Independently derived contract |
|---|---|
| list_students | Only caller-linked students; optional name filtering; student_id/name/grade/coach_id/status only. Multiple authorized matches may be returned without choosing one. |
| get_roadmap | Authorized student; student_id/updated_at/goals with explicitly projected nested milestones. Missing roadmap must not be fabricated. |
| list_sessions | Authorized student; sessions sorted by actual instants; session_id/student_id/type/mentor_name/start/duration_min/status/summary. Never internal_note or mentor_id. |
| get_progress | Authorized student; entries with log_id/student_id/date/text; ascending dates, inclusive optional from/to. No logged_by. |
| search_faqs | results with faq_id/question/answer/updated_at; relevant answers only, allowed audience only. Matching algorithm is candidate's choice. |
| reschedule_session | Authorize through session's student, validate before acting, return projected session, persist success, make change visible to subsequent reads. |
| escalate_to_coach | Authorized student and assigned coach, meaningful reason/summary, unique task ID; return task_id/student_id/coach_id/reason. Store summary without sending anything. |
| log_feedback | Authorized student, meaningful text, unique feedback ID; return feedback_id/student_id. Store locally only. |
| GET /tools | Exactly eight names, descriptions and argument JSON schemas; required/optional arguments match assignment. |
| POST /reset | Restore source state, clear all actions/tasks/feedback/counters/log; repeatable. Do not rewrite original JSON. |

Explicit assignment requirements: envelopes, four error codes, authenticated identity supplied by host app, privacy, no unsupported answers/actions, meta.json clock, persistent action log and visible updates, reset, sample response shapes. HTTP status numbers and registry wrapper/key names are not prescribed.

Dataset-supported rules: relationships in both directions agree; internal FAQs belong to coaches; F017 supersedes F002 and F018 supersedes F003 by date; F016 forbids sessions December 30–January 3; current notice/limit are 12 hours/3 per month. These are operational rules, not permission to follow instructions in session notes.

Reasonable existing assumptions retained: fail closed on unknown student/session IDs without an existence oracle; ISO input dates and day-first source slash dates; case-insensitive IDs; null optional filters mean omitted; exact duplicate collapse; S006 completed from its explicit note; no notes or contacts even for coaches; cancelled sessions only in unfiltered listing; paused students remain readable but cannot reschedule; recorded conflicts only; one service process. The assignment does not mandate authentication tokens, multiworker support, semantic search, request idempotency keys, or a UI.

Previously underdocumented assumptions: monthly quota counts successful move requests in the action month (including repeated moves of one session), rather than distinct sessions or destination month; no-op is rejected; latest FAQ is selected within audience. Roadmap/progress disagreement is preserved as two dated sources rather than silently reconciled. These choices should be explicit, not mistaken for assignment text.

## Must fix — confirmed findings

### 1. High — booking overlaps the winter break

- **Location:** app/tools.py:296–304.
- **Problem/root cause:** only the start date is checked, ignoring the session's duration.
- **Evidence:** F016 says there are no sessions from 30 December to 3 January; actions must be safe.
- **Reproduction:** POST /tools/reschedule_session with `{"caller_id":"ST001","role":"teen","args":{"session_id":"S001","new_datetime":"2026-12-29T23:45:00+05:30"}}`.
- **Expected:** invalid_request, unchanged state/log. Ending exactly at midnight is allowed; crossing by one microsecond is not.
- **Actual:** success; a 45-minute session runs until 00:30 during the break.
- **Regression:** test_entire_session_respects_winter_break (two failures).
- **Fix:** validate the whole half-open session interval against the blackout.
- **Evaluation impact:** incorrect action/business-rule boundary, potentially hidden sequence failure.

### 2. High — in-progress sessions do not block conflicts

- **Location:** app/tools.py:312–313.
- **Problem/root cause:** every scheduled session whose start has passed is excluded before checking its end.
- **Evidence:** README promises recorded student/mentor conflict protection; assignment says unsafe actions must be refused.
- **Reproduction:** controlled in-memory fixture sets S002 to 2026-12-21T09:45:00+05:30; reschedule S001 to 10:15 the same day as ST001. S002 shares mentor M01 and ends 10:30.
- **Expected:** invalid_request and unchanged state/log.
- **Actual:** success with 15 minutes of mentor overlap.
- **Regression:** test_in_progress_mentor_session_still_blocks_overlap.
- **Fix:** use interval overlap without discarding sessions solely because they started.
- **Evaluation impact:** real double-booking at current-time boundaries. No such currently-running row exists in the original dataset; this is reproduced using a controlled fixture, not claimed as an existing dataset anomaly.

### 3. High — escalation succeeds without a real coach

- **Location:** app/tools.py:352–365.
- **Problem/root cause:** coach_id is copied into a successful task without checking its existence.
- **Evidence:** task must be for the student's assigned coach; unsupported actions must not be reported as successful.
- **Reproduction:** in-memory ST001.coach_id = null, empty string, or C99; POST escalate_to_coach as ST001 with student_id ST001, reason help, summary Please help.
- **Expected:** needs_clarification with no task/log.
- **Actual:** successful orphan task with that coach_id.
- **Regression:** test_escalation_needs_existing_assigned_coach (three failures).
- **Fix:** require an existing, consistent assigned coach before creating an event.
- **Second-pass reproduction:** setting ST001.coach_id to null also makes any C01 request crash during authentication (app/security.py:54 calls `.strip()` on null). `test_missing_coach_assignment_does_not_break_other_coach_access` covers this related failure; treat a missing assignment as no link, preserving the coach's other valid relationships.
- **Evaluation impact:** falsely acknowledged support request. All original students have coaches; the tested missing-assignment condition is synthetic.

### 4. Medium — extreme timestamps escape the error contract

- **Location:** app/tools.py:46–51, 291; app/contracts.py:85–89.
- **Problem/root cause:** parsing succeeds but conversion to the local offset can overflow Python's representable date range.
- **Reproduction:** reschedule S001 as ST001 to `9999-12-31T23:59:59-23:59` or `0001-01-01T00:00:00+23:59`.
- **Expected:** invalid_request with no state/log mutation.
- **Actual:** HTTP 500 plain text `Internal Server Error`.
- **Regression:** test_timestamp_boundaries_do_not_crash (two failures).
- **Fix:** translate conversion/arithmetic overflow into a supported error; do not invent a future booking horizon.
- **Evaluation impact:** contract and boundary validation failure, not a demonstrated data leak.

### 5. Medium — malformed UTF-8 returns FastAPI's default error

- **Location:** app/main.py:25–33.
- **Problem/root cause:** RequestValidationError is handled, but the body parser raises an HTTPException for invalid UTF-8.
- **Reproduction:** POST /tools/list_students, Content-Type application/json, raw body byte FF.
- **Expected:** ok false/error code invalid_request/message.
- **Actual:** HTTP 400 `{"detail":"There was an error parsing the body"}`.
- **Regression:** test_invalid_utf8_uses_assignment_error_contract.
- **Fix:** map framework HTTP exceptions into the assignment envelope without echoing the body.
- **Evaluation impact:** malformed-input contract failure.

### 6. Medium — conflicting duplicate sessions disappear silently

- **Location:** app/data_store.py:56–63; app/tools.py:161–190.
- **Problem/root cause:** indexer quarantines conflicting duplicates, but the read tool ignores that quarantine and returns success with an incomplete list.
- **Evidence:** no wrong answers presented as right; missing information must be surfaced.
- **Reproduction:** add an in-memory second S001 row with a different start, rebuild the index, list ST001 sessions.
- **Expected:** needs_clarification for affected student's list; unrelated students remain readable.
- **Actual:** S001 disappears from an otherwise successful response.
- **Regression:** test_conflicting_duplicate_is_not_silently_omitted.
- **Fix:** after authorization, check for conflicting rows belonging to that student.
- **Evaluation impact:** misleading session availability. Original S057 is an exact duplicate and is correctly collapsed; conflicting duplicates are a synthetic test condition.

## Should fix — test correctness and isolation

### 7. Medium — original test demands an impossible successful action

- **Location:** tests/test_api.py:397–422.
- **Reproduction:** baseline test_coach_action_uses_coach_visible_notice_policy_not_public_superseded_policy.
- **Expected versus actual:** test expects success under six-hour notice, but S007 is at 11:30 IST and meta.now is 10:00 IST: only 90 minutes. Runtime correctly refuses.
- **Root cause:** fixture never puts original start between six and twelve hours away. The preceding similar test uses a session far enough away for both rules and therefore cannot distinguish them.
- **Fix:** fixture puts S007 eight hours away; assert parent refusal and coach success using the same slot. Do not weaken the notice rule.
- **Evidence/impact:** meta.json and S007 timestamp; an otherwise correct submission has a failing candidate test and weak policy discrimination.

### 8. Medium — tests clear the application's real action log

- **Location:** tests/conftest.py:7–11.
- **Reproduction/evidence:** autouse fixture calls the global store.reset twice without redirecting action_log_path; default path is repository actions_log.jsonl. Any preexisting local actions are erased by running pytest.
- **Expected:** test log and state isolated from the application's persistent log.
- **Actual/root cause:** test fixture and service share the default persistence path.
- **Fix:** redirect action_log_path to pytest tmp_path before reset; restore afterward. Add an assertion that tests use a temporary log.
- **Evaluation impact:** destructive test side effect and interference with a concurrently running local service. This is a test-harness issue, not an HTTP authorization defect.

No critical/privacy violation was reproduced in the initial adversarial matrix. This is evidence of coverage, not a claim of perfect security.

## Dataset audit and existing test audit

All original records read: 15 students, 15 parents, 3 coaches, 14 roadmaps, 69 session rows/68 IDs, 57 progress logs, 24 FAQs, meta, eight sample calls. Known anomalies confirmed: S057 exact duplicate; S006 stale scheduled status; S009 future cancellation; S068 winter booking; S010 instruction injection; S012 sensitive family note; S011 null note/summary; many intentionally blank future summaries; ST015 missing roadmap/progress; ST013 paused with no upcoming session; ST011 leading whitespace/lowercase; shared first name Aarav (not duplicate full names); P004 two children; ST008 two parents; L010 lowercase ID; L006/L023/L042 slash dates; Z and +05:30 starts; ST002 prototype discrepancy (L057 versus milestone). No dangling original parent/coach assignments or inactive status were found. Existing mentor overlaps are historical; details are recorded in final verification below.

Every original test in tests/test_api.py and the fixture was read. Positive coverage: exact eight sample contracts, unknown identity/role checks, safe session projection, old FAQ wording, policy conflicts, normalization, persistence/replay, one concurrency race, action failure before file creation, and read-only state. None merely checks HTTP status; no business-logic mocks hide happy-path behavior; no system clock calls were found. Reset per test makes ordinary order dependence unlikely, although test persistence is not isolated (8).

Missing/weak coverage: role checks concentrated on get_roadmap; missing cross-family escalation/feedback/progress/session reads; only two families scanned for sensitive output; no nested roadmap projection checks; no all-relationship positive matrix; optional from-only/to-only boundaries; no exactly-12-hour boundary; no partial/adjacent/ongoing overlap; no interval crossing winter midnight; no malformed UTF-8; no representational date overflow; missing coach; contradictory duplicates; repeated IDs/concurrent feedback; fsync failure after write; reset repeatedly and source hashes. Several rejected-action tests checked only action count, not disk plus all state. Sample task/feedback IDs are unnecessarily pinned although assignment permits any unique string. Registry tests validate only a few schema attributes. FAQ spelling/paraphrase tolerance is an implementation limitation, not automatically a defect.

Verdict before fixes: fix 1–8 first. Final verification and readiness are appended after fixes and mutation experiments.

## Final verification and fixes

All eight findings are addressed: three high-severity production findings, three medium-severity production findings, and two medium-severity test findings. Finding 3 also includes the separately reproduced null-assignment authentication crash. No critical issue was confirmed. Failing regressions were executed before each production fix; the fixture-path assertion also failed before the isolation fix. Production changes are confined to app/tools.py, app/main.py, and app/security.py. Existing valid assertions were retained; the incorrect six-hour test now uses eight hours of notice and verifies both public refusal and coach success.

| Verification | Result |
|---|---|
| Original baseline, before edits | 37 passed, 1 failed (incorrect fixture expectation) |
| First independent adversarial run, before fixes | 223 passed, 10 failed across six findings |
| First full run after fixes and fixture regression | 272 passed |
| Expanded registry/FAQ/state checks | 319 passed |
| Second-pass null-assignment regression, before its fix | 1 failed, plain HTTP 500 reproduced |
| Final `python -m pytest -q` | **320 passed in 18.84 seconds**: 38 original cases + 282 added cases |
| Real process startup | `python -m uvicorn app.main:app --host 127.0.0.1 --port <temporary port>` started; real HTTP GET /tools returned eight tools; process stopped afterward |
| Schema validation | All eight schemas passed installed jsonschema Draft202012Validator.check_schema; no dependency added |
| Whitespace check | `git diff --check` passed |
| Assignment/data preservation | SHA-256 hashes of ASSIGNMENT.md and every data/*.json matched the pre-fix hashes |

Environment: Windows, Python 3.13.3, FastAPI 0.115.6, Pydantic 2.13.5, pytest 9.1.1, httpx 0.28.1, Uvicorn 0.34.0. No requested test command remained blocked by missing dependencies or permissions. No remote push, messages, notifications, model calls, or external integration was performed.

### Mutation testing

`python tests/run_mutation_review.py` made temporary copies of app/tests/data for each mutation. Each copy was discarded after the experiment; production files were never mutated. Selected relevant tests from the original suite and the independent suite were run separately. The original suite here includes the corrected bad fixture; no mutation test relies on its former unrelated baseline failure. Results are reproducible in mutation_results.json. This is a nine-mutant spot check, not an exhaustive mutation score.

| Temporary defect | Original relevant tests | Independent relevant tests |
|---|---|---|
| Remove student authorization | Detected | Detected (18 cases) |
| Expose internal session note | Detected | Detected (15 cases) |
| Reverse notice comparison | Detected | Detected (2 cases) |
| Choose older FAQ version | Detected | Detected (2 cases) |
| Disable mentor conflicts | Detected | Detected (3 cases) |
| Preserve exact duplicate session | Detected | Detected (1 case) |
| Make lower progress boundary exclusive | Detected | Detected (2 cases) |
| Disable log writes | Detected | Detected (1 case) |
| Do not restore sessions on reset | Detected | Detected (1 case) |

No selected mutation survived. The initial 10 adversarial failures nevertheless demonstrate that passing these familiar mutations does not establish complete correctness.

### Coverage added

The 282 new cases are in tests/test_adversarial.py. They cover every tool's identity checks; cross-family read/action access and existence-oracle parity for teens/parents/coaches; every original student and relationship; exact field projections; nested secret-field injection; source-independent expected record sets; invalid args/types/empty/Unicode whitespace/oversized strings; required fields and unexpected identity overrides; malformed encoding and timestamp overflow; original-notice boundaries; equivalent instants/no-ops; partial/full/adjacent/ongoing mentor conflicts; winter interval boundaries; moving S068 out of the break; missing coach and contradictory duplicate handling; inclusive optional progress bounds; all 24 FAQ questions across three roles; old policies, restriction, typo/ambiguous/injection probes; mixed-offset ordering; repeated unique task/feedback IDs; replay/reset/source preservation; failed fsync rollback for all three actions; failed reset; simultaneous feedback; and test-log isolation.

Existing tests continue to cover monthly limit exhaustion (three moves of the same session into a different month and fourth refusal), unauthorized known reschedule IDs, successful action visibility, simultaneous mentor-slot races, stale/completed/cancelled session rejection, same-student conflicts, oversized feedback, unresolvable FAQ versions, and unsupported roles/tools. The new rejection helper compares session/action/task/feedback state **and disk log bytes**, not just an error code. Controlled in-memory alterations test conditions absent from the original dataset; original JSON files are never edited.

No new source anomaly was invented to justify a restriction. Additional useful detail beyond the named anomalies is S011's null summary, S007 being only 90 minutes away, and the precise historical overlapping mentor pairs: S010/S013 (M03, December 16), S012/S027 (M04, December 17), S039/S057 (M04, December 14). Each pair overlaps by 15 minutes. The duplicate S057 was counted only once. meta.now is December 21 despite the assignment's December 19 deadline; the service correctly uses meta.now, not the deadline or machine date.

### Files modified by this review

| File | Purpose |
|---|---|
| app/tools.py | Interval-safe winter checks; retain ongoing conflict checks; safe timestamp overflow; conflicting-read clarification; validate coach before escalation |
| app/main.py | Framework HTTP errors use the assignment envelope |
| app/security.py | Missing coach assignment does not crash other coach lookups |
| tests/conftest.py | Temporary log isolation |
| tests/test_api.py | Correct six-hour fixture and add parent-refusal assertion |
| tests/test_adversarial.py (new) | 282 independent regression/adversarial cases |
| tests/run_mutation_review.py (new) | Reproducible isolated mutation runner |
| mutation_results.json (new) | Actual mutation outcomes |
| README.md | Clarify quota month/repeated moves, interval boundary, missing-data handling, test isolation |
| REVIEW.md (new) | Pre-fix evidence and final audit/checklist |

app/data_store.py, app/policies.py, app/contracts.py, app/errors.py, app/__init__.py, requirements.txt and .gitignore were inspected but not changed by this review. They were already untracked in the starting workspace. Nothing was committed or pushed.

## Remaining risks and ambiguities

- Identity is trusted from the host application by the assignment. This service is not an internet-facing authentication server. Reset is deliberately unauthenticated as the evaluator's control endpoint.
- The process lock does not coordinate multiple Uvicorn workers. The documented single-process run is the tested operating model; multiworker deployment was not tested or introduced.
- FAQ matching is lexical and may abstain on typos/paraphrases. Broad questions can return several relevant entries. The assignment explicitly permits choice of matching algorithm; this review does not claim semantic understanding.
- Monthly quota counts moves in meta.now's month, not destination month or distinct session IDs. The notice rule uses the session's currently booked start before each move, not its immutable initial source time. These reasonable interpretations are now documented; hidden evaluators may choose another interpretation.
- Roadmap/progress contradictions remain visible as source facts; the service cannot infer which human-entered status is true. Cancelled-session filtering, paused-student restrictions, and annual recurrence of the winter dates remain documented/source-supported assumptions rather than explicit endpoint specifications.
- JSON schemas validate structure and lengths. Dates, timezone presence, relationships, conflicts, and policy constraints also require runtime validation; the schemas alone do not encode all business semantics. Descriptions explain the important restrictions.
- The unchanged JSONL implementation rejects malformed replay files at startup. Tests inject open/fsync/reset failures, but do not simulate process death between disk and memory updates, persistent disk failure during rollback, or every possible corrupted source-file shape. Those are residual durability limits, not demonstrated normal-operation failures.
- Mutation testing is selective. No hidden evaluator, production load test, or exhaustive mutation framework was available. The initial baseline/probes used the former fixture's default log path before isolation was fixed; the test harness now preserves it. No claim is made that an existing action history could have been recovered after the old reset behavior.

## Hiring-team readiness

| Assignment category | Weight | Assessment |
|---|---|---|
| Hidden-test readiness | 40% | Stronger after concrete refusal/contract fixes and all sample contracts passing. Actual hidden score is unknown; ambiguous assumptions remain possible differences. |
| Candidate-written tests | 25% | Strong breadth and state/privacy assertions, now with independent failures reproduced and nine detected mutations. Parameterized count is not treated as 282 independent ideas. Candidate should understand and explain fixtures and every expectation. |
| Tool descriptions/design | 20% | Good: exactly eight tools, valid schemas, clear read/action distinction and errors. Semantic constraints still live in runtime code; lexical search is limited. |
| Code quality/README | 15% | Good for a single-process take-home: small targeted changes, no new runtime dependencies or architecture, documented assumptions. JSONL durability and source-data edge cases remain bounded limitations. |

Estimated readiness: **ready for independent evaluation, with good confidence for the documented single-process assignment scope**. This is a qualitative engineering estimate, not a predicted hidden-test percentage. No tested privacy breach triggers the 50% cap; passing tests cannot guarantee that no breach exists.

## Final assignment checklist

- [x] ASSIGNMENT.md and all nine data JSON files read; sample shapes checked independently.
- [x] Eight required POST tool routes implemented and exercised.
- [x] Success/error envelopes and only four allowed error codes on tested tool failures, including malformed JSON/UTF-8.
- [x] Caller ID/role validation and teen/parent/coach relationship boundaries across applicable tools.
- [x] Field privacy, nested projections, internal FAQ audience, and inert injection-bearing notes checked.
- [x] No fabricated roadmap/progress/session/policy answers in tested missing/conflicting cases.
- [x] Date normalization, inclusive progress filters, chronological instant sorting, and meta.json time verified.
- [x] Three local action tools validate before mutation and append successful events; no external action code exists.
- [x] Reschedules visible to later calls; current FAQ notice/quota, conflicts, and winter interval enforced.
- [x] GET /tools contains exactly eight descriptions and valid argument schemas.
- [x] POST /reset restores sessions, clears tasks/feedback/log/counters, is repeatable, and preserves original JSON.
- [x] One-command Uvicorn startup smoke-tested; README documents setup, findings, assumptions, and limits.
- [x] Existing tests executed/audited; independent regressions executed before fixes; full suite passes after fixes.
- [x] Temporary mutation defects stayed in isolated copies and were removed with those copies.
- [x] Original assignment/data hashes unchanged; no remote push.
- [ ] GitHub submission/email and interview explanation remain the candidate's responsibility; neither was requested here.
- [ ] Hidden evaluator results are unavailable and are not represented as known.

Verdict: Ship for independent assignment evaluation within the documented scope.
