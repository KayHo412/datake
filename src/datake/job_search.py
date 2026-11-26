"""Local job-listing normalization, deduplication, and application tracking."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import ssl
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse
from urllib.request import Request, urlopen

import certifi
import pandas as pd

from datake.config import JobPreferences


@dataclass(frozen=True)
class JobListing:
    """A normalized job listing suitable for manual review."""

    title: str
    company: str
    location: str
    url: str
    remote: str
    salary: str
    posted_at: str
    skills: str = ""
    description: str = ""
    status: str = "new"
    notes: str = ""

    @property
    def listing_id(self) -> str:
        identity = "|".join(
            value.strip().lower()
            for value in (self.title, self.company, self.location, self.url)
        )
        return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]


def score_listing(
    listing: dict[str, Any],
    preferences: JobPreferences,
) -> dict[str, Any]:
    """Add a deterministic 0-100 preference score and human-readable reasons."""
    score = 0
    reasons: list[str] = []
    searchable = " ".join(
        str(listing.get(key, ""))
        for key in ("title", "company", "location", "remote", "skills", "description")
    ).lower()

    title_matches = [title for title in preferences.titles if title in searchable]
    if title_matches:
        score += 40
        reasons.append("title preference")

    location_matches = [
        location for location in preferences.locations
        if location in searchable
    ]
    if location_matches:
        score += 20
        reasons.append("location preference")

    skill_matches = [skill for skill in preferences.skills if skill in searchable]
    if skill_matches:
        score += min(30, 30 * len(skill_matches) // max(1, len(preferences.skills)))
        reasons.append("skills match")

    keyword_matches = [
        keyword for keyword in preferences.keywords if keyword in searchable
    ]
    if keyword_matches:
        score += 10
        reasons.append("keyword match")

    remote = str(listing.get("remote", "")).lower()
    if preferences.remote_only:
        location = str(listing.get("location", "")).lower()
        if remote in {"true", "yes", "remote", "1"} or "remote" in location:
            score += 10
            reasons.append("remote preference")
        else:
            score = max(0, score - 20)

    enriched = dict(listing)
    enriched["match_score"] = min(100, score)
    enriched["match_reasons"] = (
        ", ".join(reasons) if reasons else "No strong preference match"
    )
    return enriched


class JobSearchStore:
    """SQLite-backed store for listings and manually maintained applications."""

    def __init__(self, database: Path) -> None:
        self.database = database
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(database) as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS job_listings (
                    listing_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    company TEXT NOT NULL,
                    location TEXT NOT NULL,
                    url TEXT NOT NULL,
                    remote TEXT NOT NULL,
                    salary TEXT NOT NULL,
                    posted_at TEXT NOT NULL,
                    skills TEXT NOT NULL DEFAULT '',
                    description TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    notes TEXT NOT NULL,
                    imported_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            existing = {
                row[1] for row in connection.execute("PRAGMA table_info(job_listings)")
            }
            if "skills" not in existing:
                connection.execute(
                    "ALTER TABLE job_listings "
                    "ADD COLUMN skills TEXT NOT NULL DEFAULT ''"
                )
            if "description" not in existing:
                connection.execute(
                    "ALTER TABLE job_listings "
                    "ADD COLUMN description TEXT NOT NULL DEFAULT ''"
                )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS job_preferences (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    preferences TEXT NOT NULL,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )

    def get_preferences(self, fallback: JobPreferences) -> JobPreferences:
        with sqlite3.connect(self.database) as connection:
            row = connection.execute(
                "SELECT preferences FROM job_preferences WHERE id = 1"
            ).fetchone()
        if not row:
            return fallback
        try:
            payload = json.loads(row[0])
        except json.JSONDecodeError:
            return fallback
        return JobPreferences(
            titles=tuple(str(value).lower() for value in payload.get("titles", [])),
            locations=tuple(
                str(value).lower() for value in payload.get("locations", [])
            ),
            skills=tuple(str(value).lower() for value in payload.get("skills", [])),
            keywords=tuple(str(value).lower() for value in payload.get("keywords", [])),
            remote_only=bool(payload.get("remote_only", False)),
            sources=tuple(
                str(value).strip()
                for value in payload.get("sources", [])
                if str(value).strip()
            ),
            minimum_score=max(0, min(100, int(payload.get("minimum_score", 0)))),
        )

    def save_preferences(self, preferences: JobPreferences) -> None:
        payload = {
            "titles": list(preferences.titles),
            "locations": list(preferences.locations),
            "skills": list(preferences.skills),
            "keywords": list(preferences.keywords),
            "remote_only": preferences.remote_only,
            "sources": list(preferences.sources),
            "minimum_score": preferences.minimum_score,
        }
        with sqlite3.connect(self.database) as connection:
            connection.execute(
                """
                INSERT INTO job_preferences (id, preferences)
                VALUES (1, ?)
                ON CONFLICT(id) DO UPDATE SET
                    preferences = excluded.preferences,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (json.dumps(payload),),
            )

    def import_listings(self, listings: list[JobListing]) -> int:
        """Insert new listings and update duplicate metadata without duplication."""
        inserted = 0
        with sqlite3.connect(self.database) as connection:
            for listing in listings:
                cursor = connection.execute(
                    """
                    INSERT OR IGNORE INTO job_listings
                        (listing_id, title, company, location, url, remote, salary,
                         posted_at, skills, description, status, notes)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        listing.listing_id,
                        listing.title,
                        listing.company,
                        listing.location,
                        listing.url,
                        listing.remote,
                        listing.salary,
                        listing.posted_at,
                        listing.skills,
                        listing.description,
                        listing.status,
                        listing.notes,
                    ),
                )
                inserted += cursor.rowcount
        return inserted

    def list_listings(
        self,
        *,
        status: str | None = None,
        preferences: JobPreferences | None = None,
    ) -> list[dict[str, Any]]:
        query = """
            SELECT listing_id, title, company, location, url, remote, salary,
                   posted_at, skills, description, status, notes
            FROM job_listings
        """
        parameters: tuple[str, ...] = ()
        if status:
            query += " WHERE status = ?"
            parameters = (status,)
        query += " ORDER BY posted_at DESC, company, title"
        with sqlite3.connect(self.database) as connection:
            rows = connection.execute(query, parameters).fetchall()
        names = (
            "listing_id",
            "title",
            "company",
            "location",
            "url",
            "remote",
            "salary",
            "posted_at",
            "skills",
            "description",
            "status",
            "notes",
        )
        listings = [dict(zip(names, row, strict=True)) for row in rows]
        if preferences is not None:
            listings = [score_listing(listing, preferences) for listing in listings]
            listings = [
                listing
                for listing in listings
                if listing["match_score"] >= preferences.minimum_score
            ]
            listings.sort(key=lambda item: item["match_score"], reverse=True)
        return listings

    def update_listing(
        self,
        listing_id: str,
        *,
        status: str | None = None,
        notes: str | None = None,
    ) -> None:
        updates: list[str] = []
        values: list[str] = []
        if status is not None:
            if status not in {"new", "reviewed", "applied", "interview", "rejected"}:
                raise ValueError(f"Unsupported application status: {status}")
            updates.append("status = ?")
            values.append(status)
        if notes is not None:
            updates.append("notes = ?")
            values.append(notes)
        if not updates:
            raise ValueError("Provide status or notes to update")
        values.append(listing_id)
        with sqlite3.connect(self.database) as connection:
            cursor = connection.execute(
                f"UPDATE job_listings SET {', '.join(updates)} WHERE listing_id = ?",
                values,
            )
        if cursor.rowcount == 0:
            raise ValueError(f"Unknown listing: {listing_id}")

    def export_excel(
        self,
        output: Path,
        preferences: JobPreferences | None = None,
    ) -> Path:
        """Export listings and a status summary as separate Excel sheets."""
        listings = self.list_listings(preferences=preferences)
        frame = pd.DataFrame(listings)
        summary = (
            frame.groupby("status", as_index=False)
            .size()
            .rename(columns={"size": "count"})
            if not frame.empty
            else pd.DataFrame(columns=["status", "count"])
        )
        output.parent.mkdir(parents=True, exist_ok=True)
        with pd.ExcelWriter(output, engine="openpyxl") as writer:
            frame.to_excel(writer, sheet_name="Job matches", index=False)
            summary.to_excel(writer, sheet_name="Summary", index=False)
        return output


def scrape_nokia_jobs(source_url: str, limit: int = 100) -> list[JobListing]:
    """Scrape public Nokia requisitions through their Oracle public API."""
    parsed = urlparse(source_url)
    if parsed.scheme != "https" or parsed.hostname != "jobs.nokia.com":
        raise ValueError("Nokia source must use HTTPS on jobs.nokia.com")

    query = parse_qs(parsed.query)
    location_id = query.get("locationId", ["300000000471640"])[0]
    api = (
        "https://fa-evmr-saasfaprod1.fa.ocs.oraclecloud.com/hcmRestApi/"
        "resources/latest/recruitingCEJobRequisitions"
    )
    params = {
        "onlyData": "true",
        "expand": (
            "requisitionList.workLocation,requisitionList.otherWorkLocations,"
            "requisitionList.secondaryLocations,flexFieldsFacet.values,"
            "requisitionList.requisitionFlexFields"
        ),
        "finder": (
            "findReqs;siteNumber=CX_1,"
            "facetsList=WORK_LOCATIONS;WORKPLACE_TYPES;TITLES;CATEGORIES;"
            "ORGANIZATIONS;POSTING_DATES;FLEX_FIELDS;LOCATIONS,"
            f"limit={limit},locationId={location_id},"
            "sortBy=POSTING_DATES_DESC"
        ),
    }
    request = Request(
        f"{api}?{urlencode(params)}",
        headers={"Accept": "application/json"},
    )
    ssl_context = ssl.create_default_context(cafile=certifi.where())
    with urlopen(request, timeout=20, context=ssl_context) as response:
        payload = json.loads(response.read().decode("utf-8"))

    items = payload.get("items") or []
    listings: list[JobListing] = []
    for item in items:
        for requisition in item.get("requisitionList") or []:
            requisition_id = str(requisition.get("Id") or "")
            title = str(requisition.get("Title") or "")
            if not requisition_id or not title:
                continue
            location = str(requisition.get("PrimaryLocation") or "Finland")
            workplace = str(requisition.get("WorkplaceType") or "")
            description = str(requisition.get("ShortDescriptionStr") or "")
            listings.append(
                JobListing(
                    title=title,
                    company="Nokia",
                    location=location,
                    url=f"https://jobs.nokia.com/en/sites/CX_1/job/{requisition_id}/",
                    remote=workplace,
                    salary="",
                    posted_at=str(requisition.get("PostedDate") or ""),
                    skills="",
                    description=description,
                )
            )
    return listings


def scrape_configured_sources(preferences: JobPreferences) -> list[JobListing]:
    """Scrape all recognized public sources configured by the user."""
    listings: list[JobListing] = []
    for source in preferences.sources:
        if urlparse(source).hostname == "jobs.nokia.com":
            listings.extend(scrape_nokia_jobs(source))
    return listings


def read_job_feed(path: Path) -> list[JobListing]:
    """Read an approved local CSV, JSON array, or JSON-lines feed."""
    if path.suffix.lower() == ".csv":
        frame = pd.read_csv(path)
    elif path.suffix.lower() == ".jsonl":
        frame = pd.read_json(path, lines=True)
    elif path.suffix.lower() == ".json":
        frame = pd.read_json(path)
    else:
        raise ValueError("Job feed must be .csv, .json, or .jsonl")
    frame = frame.fillna("")
    aliases = {
        "job_title": "title",
        "employer": "company",
        "city": "location",
        "link": "url",
        "is_remote": "remote",
        "compensation": "salary",
        "date_posted": "posted_at",
        "requirements": "skills",
        "keywords": "skills",
        "job_description": "description",
    }
    frame = frame.rename(columns=aliases)
    required = {"title", "company", "url"}
    missing = required - set(frame.columns)
    if missing:
        raise ValueError(f"Job feed is missing columns: {', '.join(sorted(missing))}")
    return [
        JobListing(
            title=str(row.get("title", "")),
            company=str(row.get("company", "")),
            location=str(row.get("location", "")),
            url=str(row.get("url", "")),
            remote=str(row.get("remote", "")),
            salary=str(row.get("salary", "")),
            posted_at=str(row.get("posted_at", "")),
            skills=str(row.get("skills", "")),
            description=str(row.get("description", "")),
        )
        for _, row in frame.iterrows()
    ]
