from __future__ import annotations

import json
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from datake.api import create_app
from datake.config import load_settings


def write_settings(tmp_path: Path) -> Path:
    config = tmp_path / "config" / "settings.json"
    config.parent.mkdir()
    config.write_text(
        json.dumps(
            {
                "paths": {
                    "input_dir": "data/input",
                    "processed_dir": "data/processed",
                    "reports_dir": "data/reports",
                    "log_file": "logs/datake.log",
                    "history_db": "data/datake.db",
                },
                "files": {"supported_extensions": [".csv"]},
                "validation": {
                    "required_columns": ["customer_id", "email"],
                    "email_columns": ["email"],
                },
                "cleaning": {
                    "drop_if_missing": ["customer_id", "email"],
                    "drop_invalid_emails": True,
                },
            }
        ),
        encoding="utf-8",
    )
    return config


def test_api_upload_process_report_and_download(tmp_path: Path) -> None:
    settings = load_settings(write_settings(tmp_path))
    client = TestClient(create_app(settings))
    content = b"customer_id,email\n1,ada@example.com\n2,bad-email\n"

    health = client.get("/health")
    uploaded = client.post(
        "/files",
        files={"file": ("customers.csv", content, "text/csv")},
    )

    assert health.status_code == 200
    assert uploaded.status_code == 201
    file_id = uploaded.json()["file_id"]

    processed = client.post(f"/files/{file_id}/process")
    assert processed.status_code == 202
    job = processed.json()
    job = client.get(f"/jobs/{job['job_id']}").json()
    assert job["status"] == "completed"
    assert job["rows_in"] == 2
    assert job["rows_out"] == 1
    assert job["rejected_rows"] == 1

    report = client.get(f"/jobs/{job['job_id']}/report")
    download = client.get(f"/files/{file_id}/download")
    assert report.status_code == 200
    assert report.json()["rows_out"] == 1
    assert download.status_code == 200
    assert b"ada@example.com" in download.content


def test_api_webhook_writes_json_input(tmp_path: Path) -> None:
    client = TestClient(create_app(load_settings(write_settings(tmp_path))))

    response = client.post(
        "/webhooks/shop",
        json=[{"customer_id": 1, "email": "ada@example.com"}],
    )

    assert response.status_code == 202
    path = Path(response.json()["path"])
    assert path.is_file()
    assert json.loads(path.read_text(encoding="utf-8"))[0]["customer_id"] == 1


def test_job_listing_import_filter_update_and_export(tmp_path: Path) -> None:
    settings = load_settings(write_settings(tmp_path))
    client = TestClient(create_app(settings))

    imported = client.post(
        "/jobs/listings/import",
        files={
            "file": (
                "jobs.json",
                b'[{"title":"Data Analyst","company":"Example","location":"Remote","url":"https://example.test/jobs/1"}]',
                "application/json",
            )
        },
    )
    assert imported.status_code == 201
    assert imported.json()["imported"] == 1

    listings = client.get("/jobs/listings").json()["listings"]
    assert len(listings) == 1
    listing_id = listings[0]["listing_id"]

    updated = client.patch(
        f"/jobs/listings/{listing_id}",
        json={"status": "applied", "notes": "Sent CV"},
    )
    assert updated.status_code == 200
    assert updated.json()["status"] == "applied"

    filtered = client.get("/jobs/listings?status=applied").json()["listings"]
    assert filtered[0]["notes"] == "Sent CV"

    exported = client.post("/jobs/listings/export")
    assert exported.status_code == 200
    assert exported.headers["content-type"] == (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )


def test_manually_create_job_listing_without_scrapable_url(tmp_path: Path) -> None:
    client = TestClient(create_app(load_settings(write_settings(tmp_path))))

    response = client.post(
        "/jobs/listings",
        json={
            "title": "Energy Analyst",
            "company": "Example Energy",
            "location": "Helsinki, Finland",
            "posted_at": "2026-11-25",
            "remote": "Hybrid",
            "salary": "€3,500/month",
            "description": "Manual entry from the company careers page.",
            "notes": "Could not scrape the site",
        },
    )

    assert response.status_code == 201
    assert response.json()["inserted"] is True
    listing = response.json()["listing"]
    assert listing["title"] == "Energy Analyst"
    assert listing["company"] == "Example Energy"
    assert listing["url"] == ""
    assert listing["status"] == "new"
    assert listing["notes"] == "Could not scrape the site"
    saved_listings = client.get("/jobs/listings").json()["listings"]
    assert len(saved_listings) == 1
    assert saved_listings[0]["listing_id"] == listing["listing_id"]

    duplicate = client.post(
        "/jobs/listings",
        json={
            "title": "Energy Analyst",
            "company": "Example Energy",
            "location": "Helsinki, Finland",
        },
    )
    assert duplicate.status_code == 201
    assert duplicate.json()["inserted"] is False
    assert len(client.get("/jobs/listings").json()["listings"]) == 1


def test_manual_job_api_validates_required_fields_and_url(tmp_path: Path) -> None:
    client = TestClient(create_app(load_settings(write_settings(tmp_path))))

    missing_title = client.post(
        "/jobs/listings",
        json={"company": "Example Energy"},
    )
    invalid_url = client.post(
        "/jobs/listings",
        json={
            "title": "Energy Analyst",
            "company": "Example Energy",
            "url": "javascript:alert(1)",
        },
    )

    assert missing_title.status_code == 422
    assert invalid_url.status_code == 422


def test_delete_job_listing_removes_it_and_rejects_unknown_listing(
    tmp_path: Path,
) -> None:
    client = TestClient(create_app(load_settings(write_settings(tmp_path))))
    created = client.post(
        "/jobs/listings",
        json={"title": "Data Analyst", "company": "Example"},
    )
    listing_id = created.json()["listing"]["listing_id"]

    deleted = client.delete(f"/jobs/listings/{listing_id}")

    assert deleted.status_code == 200
    assert deleted.json() == {"listing_id": listing_id, "status": "deleted"}
    assert client.get("/jobs/listings").json()["listings"] == []

    missing = client.delete(f"/jobs/listings/{listing_id}")
    assert missing.status_code == 404


def test_job_preferences_api(tmp_path: Path) -> None:
    settings = load_settings(write_settings(tmp_path))
    client = TestClient(create_app(settings))

    saved = client.put(
        "/jobs/preferences",
        json={
            "titles": ["Python Developer"],
            "title_match_mode": "exact",
            "locations": ["Finland"],
            "skills": ["Python", "SQL"],
            "keywords": ["Automation"],
            "remote_only": False,
            "sources": [
                "https://jobs.nokia.com/en/sites/CX_1/jobs?location=Finland&locationId=ID",
                "https://jobs.danfoss.com/job/?locale=en_GB",
                "https://jobs.fortum.com/search?searchResultView=LIST",
            ],
            "minimum_score": 30,
        },
    )
    assert saved.status_code == 200
    assert saved.json()["minimum_score"] == 30
    assert saved.json()["title_match_mode"] == "exact"
    assert saved.json()["sources"][0].endswith("locationId=ID")
    assert saved.json()["sources"][1] == "https://jobs.danfoss.com/job/?locale=en_GB"
    assert saved.json()["sources"][2] == (
        "https://jobs.fortum.com/search?searchResultView=LIST"
    )

    loaded = client.get("/jobs/preferences")
    assert loaded.status_code == 200
    assert loaded.json()["titles"] == ["python developer"]
    assert loaded.json()["title_match_mode"] == "exact"


def test_empty_job_sources_clear_past_listings_and_scrape_stays_empty(
    tmp_path: Path,
) -> None:
    client = TestClient(create_app(load_settings(write_settings(tmp_path))))
    imported = client.post(
        "/jobs/listings/import",
        files={
            "file": (
                "jobs.json",
                b'[{"title":"Old Job","company":"Example","url":"https://example.com/jobs/1"}]',
                "application/json",
            )
        },
    )
    assert imported.status_code == 201
    assert client.get("/jobs/listings").json()["listings"]

    saved = client.put(
        "/jobs/preferences",
        json={"sources": []},
    )

    assert saved.status_code == 200
    assert saved.json()["cleared_listings"] == 1
    assert client.get("/jobs/listings").json()["listings"] == []

    exported = client.post("/jobs/listings/export")
    assert exported.status_code == 200
    workbook = load_workbook(BytesIO(exported.content), read_only=True)
    assert workbook["Job matches"].max_row <= 1
    assert workbook["Summary"].max_row <= 1
    workbook.close()

    reimported = client.post(
        "/jobs/listings/import",
        files={
            "file": (
                "jobs.json",
                b'[{"title":"Old Job","company":"Example","url":"https://example.com/jobs/1"}]',
                "application/json",
            )
        },
    )
    assert reimported.status_code == 201

    scraped = client.post("/jobs/scrape")

    assert scraped.status_code == 200
    assert scraped.json() == {"scraped": 0, "imported": 0, "cleared": 1}
    assert client.get("/jobs/listings").json()["listings"] == []


def test_job_source_discovery_api(tmp_path: Path) -> None:
    client = TestClient(create_app(load_settings(write_settings(tmp_path))))
    expected = [
        {
            "title": "Explore careers",
            "url": "https://jobs.nokia.com/en/sites/CX_1/jobs",
            "snippet": "Open roles",
            "scraping_supported": True,
        }
    ]

    with patch("datake.api.discover_career_sources", return_value=expected):
        response = client.get("/jobs/sources/discover?company=Nokia")

    assert response.status_code == 200
    assert response.json() == {"company": "Nokia", "results": expected}


def test_api_rejects_unsupported_upload(tmp_path: Path) -> None:
    client = TestClient(create_app(load_settings(write_settings(tmp_path))))

    response = client.post(
        "/files",
        files={"file": ("notes.txt", b"hello", "text/plain")},
    )

    assert response.status_code == 415


def test_job_preferences_reject_non_public_sources(tmp_path: Path) -> None:
    client = TestClient(create_app(load_settings(write_settings(tmp_path))))

    response = client.put(
        "/jobs/preferences",
        json={"sources": ["https://127.0.0.1/internal"]},
    )

    assert response.status_code == 422


def test_api_requires_configured_api_key(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("DATAKE_API_KEY", "test-secret")
    client = TestClient(create_app(load_settings(write_settings(tmp_path))))

    missing = client.get("/jobs/unknown")
    authorized = client.get("/jobs/unknown", headers={"x-api-key": "test-secret"})

    assert missing.status_code == 401
    assert authorized.status_code == 404
    monkeypatch.delenv("DATAKE_API_KEY")


def test_dashboard_returns_processing_and_privacy_metrics(tmp_path: Path) -> None:
    settings = load_settings(write_settings(tmp_path))
    client = TestClient(create_app(settings))
    uploaded = client.post(
        "/files",
        files={
            "file": (
                "customers.csv",
                b"customer_id,email\n1,ada@example.com\n",
                "text/csv",
            )
        },
    )
    client.post(f"/files/{uploaded.json()['file_id']}/process")

    response = client.get("/dashboard")

    assert response.status_code == 200
    payload = response.json()
    assert payload["successful_runs"] == 1
    assert payload["recent_runs"][0]["sensitive_columns"] == {
        "email": "email"
    }
