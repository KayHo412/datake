from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import pytest

from datake.config import JobPreferences
from datake.job_search import (
    JobListing,
    JobSearchStore,
    discover_career_sources,
    is_public_career_source_url,
    read_job_feed,
    scrape_configured_sources,
    scrape_danfoss_jobs,
    scrape_generic_career_jobs,
    scrape_nokia_jobs,
)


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


def test_clear_listings_removes_all_saved_search_and_application_status(
    tmp_path: Path,
) -> None:
    store = JobSearchStore(tmp_path / "jobs.db")
    store.import_listings(
        [
            JobListing(
                title="Data Analyst",
                company="Example",
                location="Finland",
                url="https://example.test/jobs/1",
                remote="",
                salary="",
                posted_at="",
                status="applied",
                notes="Sent CV",
            )
        ]
    )

    assert store.clear_listings() == 1
    assert store.list_listings() == []
    assert store.clear_listings() == 0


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


def test_scrape_danfoss_public_api() -> None:
    payload = {
        "totalJobs": 1,
        "jobSearchResult": [
            {
                "response": {
                    "id": "51241",
                    "urlTitle": "Functional-Safety-Engineer",
                    "unifiedStandardTitle": "Functional Safety Engineer",
                    "unifiedStandardStart": "31/08/2026",
                    "jobLocationShort": ["Nanjing, CHN"],
                    "filter2": ["R&D, Technology and Engineering"],
                }
            }
        ],
    }

    class FakeResponse:
        def __enter__(self) -> FakeResponse:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self, size: int) -> bytes:
            assert size > 1
            return json.dumps(payload).encode("utf-8")

    with patch("datake.job_search.urlopen", return_value=FakeResponse()) as open_url:
        listings = scrape_danfoss_jobs(
            "https://jobs.danfoss.com/job/?locale=en_GB",
            limit=1,
            location="Finland",
        )

    request = open_url.call_args.args[0]
    request_body = json.loads(request.data)
    assert request.full_url == "https://jobs.danfoss.com/services/recruiting/v1/jobs"
    assert request_body["location"] == "Finland"
    assert request_body["pageNumber"] == 0
    assert len(listings) == 1
    assert listings[0].title == "Functional Safety Engineer"
    assert listings[0].company == "Danfoss"
    assert listings[0].location == "Nanjing, CHN"
    assert listings[0].url == (
        "https://jobs.danfoss.com/job/Functional-Safety-Engineer/51241-en_GB"
    )


def test_scrape_configured_sources_includes_danfoss() -> None:
    preferences = JobPreferences(
        titles=(),
        locations=("Finland",),
        skills=(),
        keywords=(),
        remote_only=False,
        sources=("https://jobs.danfoss.com/job/?locale=en_GB",),
    )
    expected = [
        JobListing(
            title="Engineer",
            company="Danfoss",
            location="Finland",
            url="https://jobs.danfoss.com/job/Engineer/123-en_GB",
            remote="",
            salary="",
            posted_at="",
        )
    ]

    with patch(
        "datake.job_search.scrape_danfoss_jobs",
        return_value=expected,
    ) as scrape:
        listings = scrape_configured_sources(preferences)

    scrape.assert_called_once_with(
        "https://jobs.danfoss.com/job/?locale=en_GB",
        location="Finland",
    )
    assert listings == expected


def test_scrape_configured_sources_uses_generic_parser_for_other_hosts() -> None:
    preferences = JobPreferences(
        titles=(),
        locations=(),
        skills=(),
        keywords=(),
        remote_only=False,
        sources=("https://careers.example.com/openings",),
    )
    expected = [
        JobListing(
            title="Engineer",
            company="Example",
            location="Helsinki",
            url="https://careers.example.com/jobs/123",
            remote="",
            salary="",
            posted_at="",
        )
    ]

    with patch(
        "datake.job_search.scrape_generic_career_jobs",
        return_value=expected,
    ) as scrape:
        listings = scrape_configured_sources(preferences)

    scrape.assert_called_once_with("https://careers.example.com/openings")
    assert listings == expected


def test_scrape_configured_sources_reports_unreadable_generic_page() -> None:
    preferences = JobPreferences(
        titles=(),
        locations=(),
        skills=(),
        keywords=(),
        remote_only=False,
        sources=("https://careers.example.com/openings",),
    )

    with (
        patch("datake.job_search.scrape_generic_career_jobs", return_value=[]),
        pytest.raises(ValueError, match="No jobs could be extracted"),
    ):
        scrape_configured_sources(preferences)


def test_generic_career_scraper_extracts_job_links_and_locations() -> None:
    page = b"""
    <table><tbody><tr class="data-row">
      <td><span class="jobTitle">
        <a class="jobTitle-link" href="/Fortum/job/Engineer/123/">Engineer</a>
      </span></td>
      <td><span class="jobLocation">Espoo, FIN</span></td>
    </tr></tbody></table>
    """

    with patch("datake.job_search._read_public_career_page", return_value=page):
        listings = scrape_generic_career_jobs(
            "https://jobs.fortum.com/search?searchResultView=LIST"
        )

    assert len(listings) == 1
    assert listings[0].title == "Engineer"
    assert listings[0].company == "Fortum"
    assert listings[0].location == "Espoo, FIN"
    assert listings[0].url == "https://jobs.fortum.com/Fortum/job/Engineer/123/"


def test_generic_career_scraper_reads_jobposting_jsonld() -> None:
    page = b"""
    <script type="application/ld+json">
    {"@type":"JobPosting","title":"Data Engineer",
     "url":"/jobs/data-engineer",
     "hiringOrganization":{"name":"Example"},
     "jobLocation":{"address":{"addressLocality":"Helsinki",
       "addressCountry":"Finland"}},
     "datePosted":"2026-11-25","description":"Build data pipelines."}
    </script>
    """

    with patch("datake.job_search._read_public_career_page", return_value=page):
        listings = scrape_generic_career_jobs("https://careers.example.com/jobs")

    assert listings[0].title == "Data Engineer"
    assert listings[0].company == "Example"
    assert listings[0].location == "Helsinki, Finland"
    assert listings[0].posted_at == "2026-11-25"
    assert listings[0].description == "Build data pipelines."


def test_public_career_source_validation_rejects_private_or_non_https_urls() -> None:
    assert is_public_career_source_url("https://jobs.fortum.com/")
    assert not is_public_career_source_url("http://jobs.fortum.com/")
    assert not is_public_career_source_url("https://127.0.0.1/jobs")
    assert not is_public_career_source_url("https://localhost/jobs")
    assert not is_public_career_source_url("https://jobs.fortum.com:444/jobs")


def test_discover_career_sources_unwraps_search_links() -> None:
    html = """
    <div class="result">
      <a class="result__a"
         href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fjobs.danfoss.com%2Fjob%2F">
         Explore your career at Danfoss
      </a>
      <a class="result__snippet">Open positions and career opportunities</a>
    </div>
    """

    class FakeResponse:
        def __enter__(self) -> FakeResponse:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self, size: int) -> bytes:
            assert size > len(html)
            return html.encode()

    with patch("datake.job_search.urlopen", return_value=FakeResponse()):
        results = discover_career_sources("Example Corp")

    assert len(results) == 1
    assert results[0]["url"] == "https://jobs.danfoss.com/job/"
    assert results[0]["scraping_supported"] is True


def test_discover_danfoss_uses_verified_careers_page_without_search() -> None:
    with patch("datake.job_search.urlopen") as open_url:
        results = discover_career_sources("  DANFOSS  ")

    open_url.assert_not_called()
    assert results == [
        {
            "title": "Danfoss career opportunities",
            "url": "https://jobs.danfoss.com/job/?locale=en_GB",
            "snippet": "Official Danfoss job portal",
            "scraping_supported": True,
        }
    ]


def test_discover_fortum_returns_scrapeable_careers_page() -> None:
    results = discover_career_sources("Fortum")

    assert results == [
        {
            "title": "Open jobs at Fortum",
            "url": "https://jobs.fortum.com/search?searchResultView=LIST",
            "snippet": "Official Fortum job portal",
            "scraping_supported": True,
        }
    ]


def test_discover_career_sources_reports_search_bot_challenge() -> None:
    class FakeResponse:
        def __init__(self, content: bytes) -> None:
            self.content = content

        def __enter__(self) -> FakeResponse:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self, size: int) -> bytes:
            return self.content

    with (
        patch(
            "datake.job_search.urlopen",
            side_effect=[
                FakeResponse(b"<html>anomaly detected</html>"),
                FakeResponse(b'{"search": []}'),
            ],
        ),
        pytest.raises(OSError, match="blocked this request"),
    ):
        discover_career_sources("Example Corp")


def test_discover_career_sources_falls_back_to_official_site() -> None:
    class FakeResponse:
        def __init__(self, content: bytes) -> None:
            self.content = content

        def __enter__(self) -> FakeResponse:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self, size: int) -> bytes:
            return self.content

    responses = [
        FakeResponse(b"<html>anomaly detected</html>"),
        FakeResponse(
            b'{"results":{"bindings":[{"website":{"value":'
            b'"https://example.com"}}]}}'
        ),
    ]

    with (
        patch("datake.job_search.urlopen", side_effect=responses),
        patch(
            "datake.job_search._read_public_career_page",
            return_value=(
                b'<html><a href="/careers">Careers at Example Corp</a></html>'
            ),
        ),
    ):
        results = discover_career_sources("Example Corp")

    assert results == [
        {
            "title": "Careers at Example Corp",
            "url": "https://example.com/careers",
            "snippet": "Career link found on example.com",
            "scraping_supported": True,
        }
    ]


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


def test_title_matching_is_case_insensitive_and_filters_by_title(
    tmp_path: Path,
) -> None:
    store = JobSearchStore(tmp_path / "jobs.db")
    store.import_listings(
        [
            JobListing(
                title="Network Element Support Trainees",
                company="Nokia",
                location="Tampere, Finland",
                url="https://jobs.nokia.com/en/job/1",
                remote="Onsite",
                salary="",
                posted_at="2026-11-25",
                description="Software engineer experience preferred",
            ),
            JobListing(
                title="Senior Software Engineer",
                company="Nokia",
                location="Espoo, Finland",
                url="https://jobs.nokia.com/en/job/2",
                remote="Hybrid",
                salary="",
                posted_at="2026-11-25",
            ),
        ]
    )
    similar = JobPreferences(
        titles=("TRAINEE",),
        title_match_mode="similar",
        locations=(),
        skills=(),
        keywords=(),
        remote_only=False,
    )

    similar_results = store.list_listings(preferences=similar)

    assert [listing["title"] for listing in similar_results] == [
        "Network Element Support Trainees"
    ]

    exact = JobPreferences(
        titles=("TRAINEE",),
        title_match_mode="exact",
        locations=(),
        skills=(),
        keywords=(),
        remote_only=False,
    )
    assert store.list_listings(preferences=exact) == []


def test_similar_title_matches_reordered_words_and_close_spelling(
    tmp_path: Path,
) -> None:
    store = JobSearchStore(tmp_path / "jobs.db")
    store.import_listings(
        [
            JobListing(
                title="Engineer, Software",
                company="Example",
                location="Finland",
                url="https://example.test/1",
                remote="",
                salary="",
                posted_at="",
            ),
            JobListing(
                title="Senior Sofware Engineering Specialist",
                company="Example",
                location="Finland",
                url="https://example.test/2",
                remote="",
                salary="",
                posted_at="",
            ),
        ]
    )
    preferences = JobPreferences(
        titles=("software engineer",),
        locations=(),
        skills=(),
        keywords=(),
        remote_only=False,
        title_match_mode="similar",
    )

    results = store.list_listings(preferences=preferences)

    assert len(results) == 2
