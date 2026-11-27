"""The local KKBox demo must serve its own assets and current API contract."""

from fastapi.testclient import TestClient

from src.kkbox import api
from src.kkbox.api import app


def test_demo_and_assets_are_served_by_kkbox_app():
    client = TestClient(app)
    page = client.get("/demo")
    style = client.get("/demo/assets/style.css")
    script = client.get("/demo/assets/app.js")
    favicon = client.get("/demo/assets/favicon.svg")

    assert page.status_code == style.status_code == script.status_code == favicon.status_code == 200
    assert 'id="subscriber-key"' in page.text
    assert 'id="as-of-date"' in page.text
    assert 'id="api-key"' in page.text
    assert 'data-mode="manual"' in page.text
    assert 'data-mode="batch"' in page.text
    assert 'data-mode="lookup"' in page.text
    assert 'id="batch-file"' in page.text
    assert 'id="manual-fields"' in page.text
    assert 'type="number" id="inp-customer-id"' not in page.text
    assert "/v1/predictions" in script.text
    assert "/v1/predictions/batch" in script.text
    assert "/v1/predictions/manual" in script.text
    assert "/v1/features" in script.text
    assert "localStorage.setItem" not in script.text
    assert 'href="/demo/drift" target="_blank"' in page.text


def test_drift_page_serves_only_the_generated_artifacts(monkeypatch, tmp_path):
    monkeypatch.setattr(api, "DRIFT_REPORT_DIR", tmp_path)
    client = TestClient(app)
    page = client.get("/demo/drift")
    assert page.status_code == 200
    assert 'id="feature-choice"' in page.text
    assert 'id="confusion-rows"' in page.text
    assert client.get("/demo/assets/drift.js").status_code == 200
    assert client.get("/demo/assets/drift.css").status_code == 200
    assert client.get("/demo/drift/data").status_code == 503
    assert client.get("/demo/drift/evidently").status_code == 503

    (tmp_path / "summary.json").write_text('{"mode": "pilot"}', encoding="utf-8")
    (tmp_path / "evidently.html").write_text("<h1>Evidently</h1>", encoding="utf-8")
    (tmp_path / "private.txt").write_text("private", encoding="utf-8")
    assert client.get("/demo/drift/data").json() == {"mode": "pilot"}
    evidently = client.get("/demo/drift/evidently")
    assert evidently.status_code == 200
    assert evidently.headers["content-type"].startswith("text/html")
    assert "sandbox allow-scripts" in evidently.headers["content-security-policy"]
    assert client.get("/demo/drift/private.txt").status_code == 404
