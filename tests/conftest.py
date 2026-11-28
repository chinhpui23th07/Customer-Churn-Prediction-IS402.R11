import pytest


@pytest.fixture(autouse=True)
def isolated_event_log(tmp_path, monkeypatch):
    # Keep the KKBox API event log out of the repo during tests.
    monkeypatch.setenv("KKBOX_EVENT_LOG", str(tmp_path / "api_events.jsonl"))
