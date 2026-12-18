import pytest

from app.data_store import store


@pytest.fixture(autouse=True)
def reset_service_state(tmp_path):
    original_path = store.action_log_path
    store.action_log_path = tmp_path / "actions_log.jsonl"
    try:
        store.reset()
        yield
    finally:
        store.reset()
        store.action_log_path = original_path
