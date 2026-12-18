"""Run selected tests against one deliberate defect at a time in temporary copies."""
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MUTATIONS = [
    ("authorization", "app/security.py", 'student is None or student["student_id"] not in caller.student_ids', 'student is None', 'authorization_fails_closed', 'cross_family_access'),
    ("internal_note", "app/security.py", '"summary": summary if', '"internal_note": session.get("internal_note"),\n        "summary": summary if', 'session_allowlist', 'all_relationships'),
    ("notice_comparison", "app/tools.py", 'current_start - store.now < timedelta', 'current_start - store.now > timedelta', 'reschedule_rejects_past_terminal', 'original_notice_boundary'),
    ("older_policy", "app/policies.py", 'latest_date = max(', 'latest_date = min(', 'faq_search_uses_latest', 'faq_search_relevance'),
    ("mentor_conflicts", "app/tools.py", 'if not (same_student or same_mentor):', 'if not same_student:', 'reschedule_rejects_naive', 'mentor_overlap_and_adjacency'),
    ("deduplication", "app/data_store.py", 'unique[key] = copy.deepcopy(duplicates[0])', 'unique[key] = copy.deepcopy(duplicates[0])\n                if len(duplicates) > 1:\n                    unique[key + "-extra"] = copy.deepcopy(duplicates[1])', 'sessions_handle_duplicate', 'all_relationships'),
    ("exclusive_progress", "app/tools.py", 'parsed_date < from_date', 'parsed_date <= from_date', 'progress_normalizes_case', 'optional_inclusive_progress'),
    ("no_logging", "app/data_store.py", 'log.write(line)', 'log.write("")', 'action_updates_are_visible', 'actions_repeated_unique'),
    ("reset_sessions", "app/data_store.py", '            self.sessions = copy.deepcopy(self._original_sessions)', '            pass  # mutation: reset does not restore sessions', 'action_updates_are_visible', 'actions_repeated_unique'),
]


def main():
    results = []
    for name, filename, old, new, original_selector, adversarial_selector in MUTATIONS:
        with tempfile.TemporaryDirectory(prefix="alcovia-mutation-") as temp:
            checkout = Path(temp)
            for folder in ("app", "tests", "data"):
                shutil.copytree(ROOT / folder, checkout / folder, ignore=shutil.ignore_patterns("__pycache__"))
            shutil.copy2(ROOT / "ASSIGNMENT.md", checkout / "ASSIGNMENT.md")
            target = checkout / filename
            source = target.read_text(encoding="utf-8")
            assert source.count(old) == 1, (name, source.count(old))
            target.write_text(source.replace(old, new), encoding="utf-8")
            result = {"mutation": name}
            for suite, selector in [("test_api.py", original_selector), ("test_adversarial.py", adversarial_selector)]:
                run = subprocess.run([sys.executable, "-m", "pytest", "tests/" + suite, "-q", "-k", selector, "--tb=no"], cwd=checkout, text=True, capture_output=True, timeout=60)
                result[suite] = {"exit_code": run.returncode, "summary": run.stdout.strip().splitlines()[-1] if run.stdout.strip() else run.stderr[-1000:]}
                assert run.returncode in (0, 1), result
            results.append(result)
            print(json.dumps(result), flush=True)
    (ROOT / "mutation_results.json").write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
