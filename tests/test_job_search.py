from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from datake.config import JobPreferences
from datake.job_search import JobSearchStore, read_job_feed, scrape_nokia_jobs


def test_import_deduplicates_and_tracks_status(tmp_path: Path) -> None:
    feed = tmp_path / "jobs.json"
    feed.write_text(
        json.dumps(
            [
                {
                    "title": "Data Analyst",
                    "company": "Example",
                    "location": "Remote",
                    "url": "https://example.test/jobs/1",
                },
                {
                    "title": "Data Analyst",
                    "company": "Example",
                    "location": "Remote",
                    "url": "https://example.test/jobs/1",
                },
            ]
        ),
        encoding="utf-8",
    )
    store = JobSearchStore(tmp_path / "jobs.db")

    assert store.import_listings(read_job_feed(feed)) == 1
    listing = store.list_listings()[0]
    store.update_listing(listing["listing_id"], status="applied", notes="Sent CV")

    updated = store.list_listings(status="applied")
    assert updated[0]["notes"] == "Sent CV"


def test_scrape_nokia_public_api() -> None:
    payload = {
        "items": [
            {
                "requisitionList": [
                    {
                        "Id": "41927",
                        "Title": "Network Element Support Trainee",
                        "PrimaryLocation": "Tampere, Finland",
                        "WorkplaceType": "Onsite",
                        "PostedDate": "2026-11-25",
                        "ShortDescriptionStr": "Network R&D role",
                    }
                ]
            }
        ]
    }

    class FakeResponse:
        def __enter__(self) -> FakeResponse:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self) -> bytes:
            return json.dumps(payload).encode("utf-8")

    with patch("datake.job_search.urlopen", return_value=FakeResponse()):
        listings = scrape_nokia_jobs(
            "https://jobs.nokia.com/en/sites/CX_1/jobs?locationId=300000000471640"
        )

    assert len(listings) == 1
    assert listings[0].title == "Network Element Support Trainee"
    assert listings[0].company == "Nokia"
    assert listings[0].location == "Tampere, Finland"


def test_export_excel_contains_matches_and_summary(tmp_path: Path) -> None:
    feed = tmp_path / "jobs.csv"
    pd.DataFrame(
        [
            {
                "title": "Engineer",
                "company": "Example",
                "url": "https://example.test/1",
            }
        ]
    ).to_csv(feed, index=False)
    store = JobSearchStore(tmp_path / "jobs.db")
    store.import_listings(read_job_feed(feed))

    output = store.export_excel(tmp_path / "checklist.xlsx")

    assert output.is_file()
    assert set(pd.ExcelFile(output).sheet_names) == {"Job matches", "Summary"}


def test_preferences_persist_in_sqlite(tmp_path: Path) -> None:
    store = JobSearchStore(tmp_path / "jobs.db")
    fallback = JobPreferences(
        titles=("developer",),
        locations=("finland",),
        skills=("python",),
        keywords=("analytics",),
        remote_only=False,
        sources=("https://jobs.nokia.com/en/sites/CX_1/jobs",),
        minimum_score=40,
    )

    store.save_preferences(fallback)
    loaded = store.get_preferences(JobPreferences(
        titles=("unused",), locations=(), skills=(), keywords=(), remote_only=False
    ))

    assert loaded == fallback


def test_preference_score_is_sorted_and_exported(tmp_path: Path) -> None:
    feed = tmp_path / "jobs.json"
    feed.write_text(
        json.dumps(
            [
                {
                    "title": "Python Developer",
                    "company": "Example",
                    "location": "Remote",
                    "url": "https://example.test/1",
                    "skills": "python, pandas",
                },
                {
                    "title": "Sales Manager",
                    "company": "Other",
                    "location": "London",
                    "url": "https://example.test/2",
                },
            ]
        ),
        encoding="utf-8",
    )
    store = JobSearchStore(tmp_path / "jobs.db")
    store.import_listings(read_job_feed(feed))
    preferences = JobPreferences(
        titles=("python",),
        locations=("remote",),
        skills=("python", "pandas"),
        keywords=("developer",),
        remote_only=True,
        sources=("https://jobs.nokia.com/en/sites/CX_1/jobs",),
    )

    listings = store.list_listings(preferences=preferences)

    assert listings[0]["title"] == "Python Developer"
    assert listings[0]["match_score"] >= 80
    assert "title preference" in listings[0]["match_reasons"]

    output = store.export_excel(tmp_path / "ranked.xlsx", preferences=preferences)
    exported = pd.read_excel(output, sheet_name="Job matches")
    assert "match_score" in exported.columns
