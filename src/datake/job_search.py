"""Local job-listing normalization, deduplication, and application tracking."""

from __future__ import annotations

import hashlib
import html
import ipaddress
import json
import re
import socket
import sqlite3
import ssl
from dataclasses import dataclass
from difflib import SequenceMatcher
from html.parser import HTMLParser
from math import ceil
from pathlib import Path
from typing import Any
from urllib.parse import (
    parse_qs,
    parse_qsl,
    quote,
    urlencode,
    urljoin,
    urlparse,
    urlunparse,
)
from urllib.request import (
    HTTPRedirectHandler,
    HTTPSHandler,
    Request,
    build_opener,
    urlopen,
)

import certifi
import pandas as pd

from datake.config import JobPreferences

CAREER_SOURCE_SEARCH_URL = "https://html.duckduckgo.com/html/"
KNOWN_CAREER_SOURCES = {
    "danfoss": {
        "title": "Danfoss career opportunities",
        "url": "https://jobs.danfoss.com/job/?locale=en_GB",
        "snippet": "Official Danfoss job portal",
    },
    "fortum": {
        "title": "Open jobs at Fortum",
        "url": "https://jobs.fortum.com/search?searchResultView=LIST",
        "snippet": "Official Fortum job portal",
    },
}
JOB_DETAIL_PATH = re.compile(
    r"/(?:jobs?|positions?|vacancies?|postings?)/[^/]+(?:/|$)",
    re.IGNORECASE,
)


def is_public_career_source_url(url: str, *, resolve_host: bool = False) -> bool:
    """Allow only public, HTTPS hostnames for user-selected career pages."""
    parsed = urlparse(url)
    try:
        port = parsed.port
    except ValueError:
        return False
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or port not in (None, 443)
    ):
        return False

    hostname = parsed.hostname.rstrip(".").casefold()
    if hostname in {"localhost", "localhost.localdomain"} or hostname.endswith(
        (".localhost", ".local", ".internal", ".test", ".invalid")
    ):
        return False
    try:
        ipaddress.ip_address(hostname)
        return False
    except ValueError:
        pass

    if resolve_host:
        try:
            addresses = {
                ipaddress.ip_address(result[4][0].split("%", maxsplit=1)[0])
                for result in socket.getaddrinfo(hostname, 443, type=socket.SOCK_STREAM)
            }
        except (OSError, ValueError):
            return False
        if not addresses or any(not address.is_global for address in addresses):
            return False
    return True


class _PublicRedirectHandler(HTTPRedirectHandler):
    """Prevent public job-page requests from redirecting to private hosts."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        destination = urljoin(req.full_url, newurl)
        if not is_public_career_source_url(destination, resolve_host=True):
            raise ValueError("Career page redirected to a non-public or unsafe URL")
        return super().redirect_request(req, fp, code, msg, headers, destination)


def _read_public_career_page(url: str, limit: int) -> bytes:
    if not is_public_career_source_url(url, resolve_host=True):
        raise ValueError("Career source must be a public HTTPS URL")
    context = ssl.create_default_context(cafile=certifi.where())
    opener = build_opener(HTTPSHandler(context=context), _PublicRedirectHandler())
    request = Request(
        url,
        headers={
            "Accept": "text/html,application/ld+json,application/json",
            "User-Agent": "Datake/0.1 (public job listing import)",
        },
    )
    with opener.open(request, timeout=15) as response:
        content_type = response.headers.get_content_type()
        if content_type not in {"text/html", "application/ld+json", "application/json"}:
            raise ValueError(
                f"Unsupported career page content type: {content_type}"
            )
        document = response.read(limit + 1)
    if len(document) > limit:
        raise ValueError("Career page response exceeded the size limit")
    return document


class _CareerResultParser(HTMLParser):
    """Extract search-result links and snippets without loading result pages."""

    def __init__(self) -> None:
        super().__init__()
        self.results: list[dict[str, str]] = []
        self._active: dict[str, str] | None = None
        self._active_kind: str | None = None

    def handle_starttag(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
    ) -> None:
        attributes = dict(attrs)
        classes = set((attributes.get("class") or "").split())
        if tag == "a" and "result__a" in classes:
            self._active = {"href": attributes.get("href") or "", "title": ""}
            self._active_kind = "title"
        elif tag in {"a", "div", "td"} and "result__snippet" in classes:
            self._active = {"href": "", "snippet": ""}
            self._active_kind = "snippet"

    def handle_data(self, data: str) -> None:
        if self._active is None or self._active_kind is None:
            return
        key = "title" if self._active_kind == "title" else "snippet"
        self._active[key] = f"{self._active.get(key, '')}{data}"

    def handle_endtag(self, tag: str) -> None:
        if self._active is None:
            return
        if self._active_kind == "title" and tag == "a":
            self.results.append(self._active)
            self._active = None
            self._active_kind = None
        elif self._active_kind == "snippet" and tag in {"a", "div", "td"}:
            snippet = self._active.get("snippet", "").strip()
            if snippet and self.results:
                self.results[-1]["snippet"] = snippet
            self._active = None
            self._active_kind = None


class _CareerLinkParser(HTMLParser):
    """Extract career-related links from a company's official homepage."""

    def __init__(self) -> None:
        super().__init__()
        self.links: list[tuple[str, str]] = []
        self._href: str | None = None
        self._text = ""

    def handle_starttag(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
    ) -> None:
        if tag == "a":
            self._href = dict(attrs).get("href")
            self._text = ""

    def handle_data(self, data: str) -> None:
        if self._href is not None:
            self._text += data

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._href is not None:
            self.links.append((self._href, self._text.strip()))
            self._href = None


class _CareerJobsParser(HTMLParser):
    """Extract job links, row locations, and structured JobPosting records."""

    def __init__(self) -> None:
        super().__init__()
        self.links: list[dict[str, str]] = []
        self.jsonld_blocks: list[str] = []
        self._active_link: dict[str, str] | None = None
        self._active_script = False
        self._script_data = ""
        self._row: dict[str, Any] | None = None
        self._location_depth = 0

    def handle_starttag(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
    ) -> None:
        attributes = dict(attrs)
        classes = set((attributes.get("class") or "").split())
        if tag == "tr":
            self._row = {"href": "", "title": "", "locations": []}
            self._location_depth = 0
        if tag == "a":
            self._active_link = {
                "href": attributes.get("href") or "",
                "title": "",
                "class": attributes.get("class") or "",
            }
            if self._row is not None and (
                "jobtitle" in self._active_link["class"].casefold()
                or JOB_DETAIL_PATH.search(urlparse(self._active_link["href"]).path)
            ):
                self._row["href"] = self._active_link["href"]
                self._row["title"] = ""
                self._active_link["is_job"] = "true"
        if self._row is not None and "jobLocation" in classes:
            self._location_depth += 1
        if tag == "script" and "ld+json" in (
            attributes.get("type") or ""
        ).casefold():
            self._active_script = True
            self._script_data = ""

    def handle_data(self, data: str) -> None:
        if self._active_link is not None:
            self._active_link["title"] += data
            if self._row is not None and self._active_link.get("is_job") == "true":
                self._row["title"] += data
        if self._row is not None and self._location_depth:
            self._row["locations"].append(data.strip())
        if self._active_script:
            self._script_data += data

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._active_link is not None:
            if self._active_link.get("is_job") != "true":
                self.links.append(self._active_link)
            self._active_link = None
        if tag == "span" and self._location_depth:
            self._location_depth -= 1
        if tag == "script" and self._active_script:
            self.jsonld_blocks.append(self._script_data)
            self._active_script = False
            self._script_data = ""
        if tag == "tr" and self._row is not None:
            locations = " ".join(
                dict.fromkeys(
                    part.strip()
                    for part in self._row["locations"]
                    if part.strip()
                )
            )
            self.links.append(
                {
                    "href": self._row["href"],
                    "title": self._row["title"],
                    "location": locations,
                    "class": "jobTitle-link",
                }
            )
            self._row = None
            self._location_depth = 0


def _structured_job_postings(value: Any) -> list[dict[str, Any]]:
    postings: list[dict[str, Any]] = []
    if isinstance(value, list):
        for item in value:
            postings.extend(_structured_job_postings(item))
    elif isinstance(value, dict):
        schema_type = value.get("@type", [])
        if isinstance(schema_type, str):
            schema_type = [schema_type]
        if "JobPosting" in schema_type:
            postings.append(value)
        graph = value.get("@graph")
        if graph is not None:
            postings.extend(_structured_job_postings(graph))
    return postings


def _structured_job_location(value: Any) -> str:
    locations = value if isinstance(value, list) else [value]
    parts: list[str] = []
    for location in locations:
        if not isinstance(location, dict):
            continue
        address = location.get("address", {})
        if isinstance(address, str):
            parts.append(address)
        elif isinstance(address, dict):
            fields = (
                address.get("addressLocality"),
                address.get("addressRegion"),
                address.get("addressCountry"),
            )
            text = ", ".join(str(item) for item in fields if item)
            if text:
                parts.append(text)
    return "; ".join(dict.fromkeys(parts))


def scrape_generic_career_jobs(
    source_url: str,
    *,
    company: str = "",
    limit: int = 100,
) -> list[JobListing]:
    """Best-effort scrape public JobPosting JSON-LD or conventional job links."""
    if limit < 1:
        raise ValueError("Job listing limit must be positive")
    requested_limit = min(limit, 100)
    document = _read_public_career_page(source_url, 4 * 1024 * 1024)
    parser = _CareerJobsParser()
    parser.feed(document.decode("utf-8", errors="replace"))
    parsed_source = urlparse(source_url)
    fallback_company = company.strip() or (
        parsed_source.hostname.split(".")[1].replace("-", " ").title()
        if parsed_source.hostname and len(parsed_source.hostname.split(".")) > 2
        else parsed_source.hostname or "Unknown"
    )
    listings: list[JobListing] = []
    seen: set[str] = set()

    for block in parser.jsonld_blocks:
        try:
            payload = json.loads(block)
        except json.JSONDecodeError:
            continue
        for posting in _structured_job_postings(payload):
            title = str(posting.get("title") or "").strip()
            url = urljoin(source_url, str(posting.get("url") or ""))
            if (
                not title
                or not is_public_career_source_url(url)
                or url in seen
            ):
                continue
            organization = posting.get("hiringOrganization")
            posting_company = (
                organization.get("name")
                if isinstance(organization, dict)
                else fallback_company
            )
            description = re.sub(
                r"\s+",
                " ",
                html.unescape(
                    re.sub(
                        r"<[^>]+>",
                        " ",
                        str(posting.get("description") or ""),
                    )
                ),
            ).strip()
            listings.append(
                JobListing(
                    title=title,
                    company=str(posting_company or fallback_company),
                    location=_structured_job_location(posting.get("jobLocation")),
                    url=url,
                    remote="",
                    salary="",
                    posted_at=str(posting.get("datePosted") or ""),
                    skills="",
                    description=description,
                )
            )
            seen.add(url)
            if len(listings) >= requested_limit:
                return listings

    for link in parser.links:
        title = html.unescape(link.get("title", "")).strip()
        href = html.unescape(link.get("href", "")).strip()
        url = urljoin(source_url, href)
        path = urlparse(url).path
        if (
            not title
            or not JOB_DETAIL_PATH.search(path)
            or not is_public_career_source_url(url)
            or url in seen
            or title.casefold() in {"view job", "view details", "apply"}
        ):
            continue
        listings.append(
            JobListing(
                title=title,
                company=fallback_company,
                location=link.get("location", "").strip(),
                url=url,
                remote="",
                salary="",
                posted_at="",
            )
        )
        seen.add(url)
        if len(listings) >= requested_limit:
            break
    return listings


def _discover_careers_from_wikidata(
    company: str,
) -> list[dict[str, str | bool]]:
    """Find a company's official website, then inspect its homepage links."""
    ssl_context = ssl.create_default_context(cafile=certifi.where())
    headers = {"User-Agent": "Datake/0.1 (public career page discovery)"}
    search_url = "https://www.wikidata.org/w/api.php?" + urlencode(
        {
            "action": "wbsearchentities",
            "search": company,
            "language": "en",
            "format": "json",
            "limit": 5,
        }
    )
    with urlopen(
        Request(search_url, headers=headers), timeout=8, context=ssl_context
    ) as response:
        search_document = response.read(256 * 1024 + 1)
    if len(search_document) > 256 * 1024:
        raise ValueError("Company search response exceeded the size limit")
    search_results = json.loads(search_document).get("search", [])
    exact_matches = [
        item
        for item in search_results
        if item.get("label", "").casefold() == company.casefold()
        and re.fullmatch(r"Q\d+", item.get("id", ""))
    ]
    if not exact_matches:
        return []

    entity_id = exact_matches[0]["id"]
    entity_url = "https://www.wikidata.org/w/api.php?" + urlencode(
        {
            "action": "wbgetentities",
            "ids": entity_id,
            "props": "claims",
            "format": "json",
        }
    )
    with urlopen(
        Request(entity_url, headers=headers), timeout=8, context=ssl_context
    ) as response:
        entity_document = response.read(256 * 1024 + 1)
    if len(entity_document) > 256 * 1024:
        raise ValueError("Company details response exceeded the size limit")
    entity = json.loads(entity_document).get("entities", {}).get(entity_id, {})
    website_values = [
        claim.get("mainsnak", {}).get("datavalue", {}).get("value", "")
        for claim in entity.get("claims", {}).get("P856", [])
    ]
    website = next(
        (
            value
            for value in website_values
            if isinstance(value, str)
            and urlparse(value).scheme == "https"
            and urlparse(value).hostname
        ),
        "",
    )
    if not website:
        return []

    with urlopen(
        Request(website, headers=headers), timeout=8, context=ssl_context
    ) as response:
        homepage = response.read(512 * 1024 + 1)
    if len(homepage) > 512 * 1024:
        raise ValueError("Company homepage exceeded the size limit")

    parser = _CareerLinkParser()
    parser.feed(homepage.decode("utf-8", errors="replace"))
    terms = ("career", "job", "vacanc", "opportunit", "join")
    results: list[dict[str, str | bool]] = []
    seen: set[str] = set()
    for href, title in parser.links:
        url = urljoin(website, html.unescape(href))
        parsed = urlparse(url)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or not any(term in f"{title} {href}".casefold() for term in terms)
        ):
            continue
        normalized = urlunparse(
            (parsed.scheme, parsed.netloc, parsed.path, "", parsed.query, "")
        )
        if normalized in seen:
            continue
        seen.add(normalized)
        results.append(
            {
                "title": title or f"{company} careers",
                "url": normalized,
                "snippet": f"Career link found on {urlparse(website).hostname}",
                "scraping_supported": is_public_career_source_url(normalized),
            }
        )
        if len(results) == 8:
            break
    return results


def discover_career_sources(company_name: str) -> list[dict[str, str | bool]]:
    """Find public career-page links via search results; never fetch result sites."""
    company = " ".join(company_name.split())
    if not company or len(company) > 120:
        raise ValueError("Enter a company name between 1 and 120 characters")
    known_source = KNOWN_CAREER_SOURCES.get(company.casefold())
    if known_source is not None:
        return [
            {
                **known_source,
                "scraping_supported": is_public_career_source_url(
                    known_source["url"]
                ),
            }
        ]

    params = urlencode({"q": f"{company} official careers jobs", "kl": "us-en"})
    request = Request(
        f"{CAREER_SOURCE_SEARCH_URL}?{params}",
        headers={"User-Agent": "Datake/0.1 (public career page discovery)"},
    )
    ssl_context = ssl.create_default_context(cafile=certifi.where())
    with urlopen(request, timeout=12, context=ssl_context) as response:
        document = response.read(512 * 1024 + 1)
    if len(document) > 512 * 1024:
        raise ValueError("Career search response exceeded the size limit")
    if b"anomaly" in document.lower() or b"bot challenge" in document.lower():
        results = _discover_careers_from_wikidata(company)
        if results:
            return results
        raise OSError(
            "The career search provider blocked this request, and no verified "
            "career link was found from the company's official website."
        )

    parser = _CareerResultParser()
    parser.feed(document.decode("utf-8", errors="replace"))
    candidates: list[dict[str, str | bool]] = []
    seen: set[str] = set()
    terms = ("career", "careers", "job", "jobs", "vacanc", "opportunit")
    for result in parser.results:
        href = html.unescape(result.get("href", ""))
        parsed = urlparse(href)
        if parsed.netloc.endswith("duckduckgo.com"):
            href = dict(parse_qsl(parsed.query)).get("uddg", "")
            parsed = urlparse(href)
        if parsed.scheme != "https" or not parsed.hostname:
            continue
        title = html.unescape(result.get("title", "")).strip()
        snippet = html.unescape(result.get("snippet", "")).strip()
        searchable = f"{title} {snippet}".casefold()
        if not title or not any(term in searchable for term in terms):
            continue
        normalized = urlunparse(
            (parsed.scheme, parsed.netloc, parsed.path, "", parsed.query, "")
        )
        if normalized in seen:
            continue
        seen.add(normalized)
        candidates.append(
            {
                "title": title,
                "url": normalized,
                "snippet": snippet,
                "scraping_supported": is_public_career_source_url(normalized),
            }
        )
        if len(candidates) == 8:
            break
    if not candidates:
        return _discover_careers_from_wikidata(company)
    return candidates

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
    job_title = str(listing.get("title", ""))
    title_matches = [
        title
        for title in preferences.titles
        if _title_matches(job_title, title, preferences.title_match_mode)
    ]
    if title_matches:
        score += 40
        reasons.append("title preference")

    searchable = " ".join(
        str(listing.get(key, ""))
        for key in ("company", "location", "remote", "skills", "description")
    ).casefold()
    location_matches = [
        location for location in preferences.locations
        if location.casefold() in str(listing.get("location", "")).casefold()
    ]
    if location_matches:
        score += 20
        reasons.append("location preference")

    skill_matches = [
        skill
        for skill in preferences.skills
        if skill.casefold() in searchable
    ]
    if skill_matches:
        score += min(30, 30 * len(skill_matches) // max(1, len(preferences.skills)))
        reasons.append("skills match")

    keyword_matches = [
        keyword
        for keyword in preferences.keywords
        if keyword.casefold() in searchable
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


def _title_matches(job_title: str, preference: str, mode: str) -> bool:
    """Match titles exactly as phrases or flexibly by all query words."""
    normalized_title = " ".join(job_title.casefold().split())
    normalized_preference = " ".join(preference.casefold().split())
    if not normalized_title or not normalized_preference:
        return False
    if mode == "exact":
        return re.search(
            rf"(?<!\w){re.escape(normalized_preference)}(?!\w)",
            normalized_title,
        ) is not None

    title_words = re.findall(r"\w+", normalized_title)
    query_words = re.findall(r"\w+", normalized_preference)
    normalized_title_words = [
        _normalize_title_word(word) for word in title_words
    ]
    remaining_title_words = list(normalized_title_words)
    for query_word in query_words:
        normalized_query = _normalize_title_word(query_word)
        if normalized_query in normalized_title_words:
            remaining_title_words.remove(normalized_query)
            continue
        similar_word = next(
            (
                title_word
                for title_word in remaining_title_words
                if SequenceMatcher(None, normalized_query, title_word).ratio()
                >= 0.82
            ),
            None,
        )
        if similar_word is None:
            return False
        remaining_title_words.remove(similar_word)
    return bool(query_words)


def _normalize_title_word(word: str) -> str:
    """Normalize common English plural endings for flexible title matching."""
    if len(word) > 4 and word.endswith("ies"):
        return f"{word[:-3]}y"
    if len(word) > 4 and word.endswith(("ches", "shes", "sses", "xes", "zes")):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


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
            title_match_mode=str(
                payload.get("title_match_mode", "similar")
            ).lower(),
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
            "title_match_mode": preferences.title_match_mode,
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

    def clear_listings(self) -> int:
        """Delete all stored job-search listings and return the deleted count."""
        with sqlite3.connect(self.database) as connection:
            cursor = connection.execute("DELETE FROM job_listings")
        return cursor.rowcount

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
            if preferences.titles:
                listings = [
                    listing
                    for listing in listings
                    if any(
                        _title_matches(
                            str(listing.get("title", "")),
                            title,
                            preferences.title_match_mode,
                        )
                        for title in preferences.titles
                    )
                ]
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


def scrape_danfoss_jobs(
    source_url: str,
    limit: int = 100,
    *,
    location: str = "",
) -> list[JobListing]:
    """Fetch public Danfoss listings through its SuccessFactors job-search API."""
    parsed = urlparse(source_url)
    if parsed.scheme != "https" or parsed.hostname != "jobs.danfoss.com":
        raise ValueError("Danfoss source must use HTTPS on jobs.danfoss.com")
    if limit < 1:
        raise ValueError("Danfoss listing limit must be positive")

    source_query = parse_qs(parsed.query)
    locale = source_query.get("locale", ["en_GB"])[0]
    search_location = location or source_query.get("location", [""])[0]
    keywords = source_query.get("keywords", [""])[0]
    page_size = 10
    requested_limit = min(limit, 100)
    max_pages = ceil(requested_limit / page_size)
    endpoint = "https://jobs.danfoss.com/services/recruiting/v1/jobs"
    ssl_context = ssl.create_default_context(cafile=certifi.where())
    listings: list[JobListing] = []

    for page_number in range(max_pages):
        payload = {
            "locale": locale,
            "pageNumber": page_number,
            "sortBy": "",
            "keywords": keywords,
            "location": search_location,
            "facetFilters": {},
            "brand": "",
            "skills": [],
            "categoryId": 0,
            "alertId": "",
            "rcmCandidateId": "",
        }
        request = Request(
            endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "User-Agent": "Datake/0.1 (public job listing import)",
            },
            method="POST",
        )
        with urlopen(request, timeout=20, context=ssl_context) as response:
            document = response.read(2 * 1024 * 1024 + 1)
        if len(document) > 2 * 1024 * 1024:
            raise ValueError("Danfoss job response exceeded the size limit")
        page = json.loads(document)
        job_results = page.get("jobSearchResult")
        if not isinstance(job_results, list):
            raise ValueError("Danfoss returned an invalid job-search response")
        if not job_results:
            break

        for result in job_results:
            if not isinstance(result, dict):
                continue
            requisition = result.get("response")
            if not isinstance(requisition, dict):
                continue
            title = str(requisition.get("unifiedStandardTitle") or "").strip()
            requisition_id = str(requisition.get("id") or "").strip()
            if not title or not requisition_id:
                continue
            url_title = str(
                requisition.get("urlTitle")
                or requisition.get("unifiedUrlTitle")
                or quote(title.replace(" ", "-"), safe="-,")
            )
            locations = requisition.get("jobLocationShort") or []
            if isinstance(locations, str):
                locations = [locations]
            location_text = ", ".join(
                str(value).strip() for value in locations if str(value).strip()
            )
            listings.append(
                JobListing(
                    title=title,
                    company="Danfoss",
                    location=location_text,
                    url=f"https://jobs.danfoss.com/job/{url_title}/{requisition_id}-{locale}",
                    remote="",
                    salary="",
                    posted_at=str(requisition.get("unifiedStandardStart") or ""),
                    skills=", ".join(
                        str(value)
                        for value in requisition.get("filter2", [])
                        if value
                    ),
                )
            )
            if len(listings) >= requested_limit:
                break
        if len(listings) >= requested_limit or len(job_results) < page_size:
            break

    return listings


def scrape_configured_sources(preferences: JobPreferences) -> list[JobListing]:
    """Scrape configured sources with a specific or best-effort public parser."""
    listings: list[JobListing] = []
    for source in preferences.sources:
        hostname = urlparse(source).hostname
        if hostname == "jobs.nokia.com":
            listings.extend(scrape_nokia_jobs(source))
        elif hostname == "jobs.danfoss.com":
            listings.extend(
                scrape_danfoss_jobs(
                    source,
                    location=preferences.locations[0] if preferences.locations else "",
                )
            )
        else:
            source_listings = scrape_generic_career_jobs(source)
            if not source_listings:
                raise ValueError(
                    f"No jobs could be extracted from {hostname or source}. "
                    "The career page may require a platform-specific adapter."
                )
            listings.extend(source_listings)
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
