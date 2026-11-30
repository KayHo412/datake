# Datake

**A practical workspace for inspecting, validating, cleaning, and tracking data.**

[Open the live Datake app](https://datake-production.up.railway.app/) ·
[Open the API documentation](https://datake-production.up.railway.app/docs)

Datake brings a review-first data workflow to the command line and web: inspect
files before changing them, apply reusable validation and cleaning rules, keep
an auditable processing history, and manage job listings and applications.
The web app and API are deployed together as one service.

## What Datake does

- Read, profile, validate, compare, and clean tabular data.
- Work with CSV, Excel (`.xlsx`), JSON, JSON Lines, and Parquet files.
- Collect data from approved APIs, files, and databases, then deliver cleaned
  results to supported destinations.
- Automate repeatable processing with dry runs, reports, history, and
  quarantine for failed inputs.
- Review job listings, track application tasks, and export a checklist.

## Get started

### Use the deployed app

Visit [datake-production.up.railway.app](https://datake-production.up.railway.app/).
The interactive API reference is available at
[`/docs`](https://datake-production.up.railway.app/docs).

### Install the CLI locally

Requirements: Python 3.11 or later.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

For optional PostgreSQL, SFTP, and S3 connectors, install the connectors extra:

```bash
pip install -e ".[dev,connectors]"
```

## CLI quick reference

```bash
# Inspect and improve a dataset
datake read data/input/customers.csv
datake profile data/input/customers.csv
datake validate data/input/customers.csv
datake clean data/input/customers.csv

# Compare, collect, or deliver data
datake compare data/input/old.csv data/input/new.csv --key customer_id
datake fetch https://api.example.com/products --output data/input/products.json
datake export data/input/products.csv \
  --sqlite data/destinations/catalog.db --table products --if-exists replace

# Automate processing and inspect outcomes
datake watch --once --dry-run
datake watch --once
datake status
datake report
```

Use `datake --help` or `datake COMMAND --help` for the full command options.
Named validation and cleaning profiles can be selected with `--profile NAME`;
use `datake profiles` to list configured profiles.

### Main commands

| Command | Purpose |
| --- | --- |
| `read`, `profile`, `validate` | Inspect data and identify quality issues without changing the source. |
| `compare` | Report rows added, removed, or changed between two datasets. |
| `clean` | Apply configured rules and write a cleaned output. |
| `fetch`, `fetch-csv`, `fetch-sqlite` | Collect data from approved endpoints or a local SQLite database. |
| `fetch-postgres`, `fetch-sftp`, `fetch-s3` | Use optional connectors to collect data. |
| `export` | Clean and deliver data to supported destinations. |
| `merge`, `watch` | Combine compatible input files or process them automatically. |
| `status`, `report` | Inspect processing totals, history, and failures. |
| `job` | Run, monitor, cancel, and inspect configured recurring jobs. |
| `jobs` | Search and manage imported job listings and application tracking. |

Run `datake COMMAND --help` for command-specific usage and options.

## Automated processing

`watch` makes file processing idempotent and auditable:

- Successfully processed inputs move to `data/archive/`.
- Files that cannot be read or processed move to `data/quarantine/`.
- Rejected rows are preserved in `data/quarantine/*_rejected.csv` with a
  `rejection_reason` column.
- Each run creates a JSON report in `data/reports/`.
- `data/datake.db` stores SHA-256 file hashes and run outcomes, so the same
  file content is not processed twice.

The default polling interval is five seconds and can be changed in
`config/settings.json`:

```json
{
  "automation": {
    "watch_interval": 5,
    "file_stability_seconds": 2
  }
}
```

For a one-off batch, use `datake watch --once`. For a long-running worker,
use `datake watch` and stop it with `Ctrl-C`. The optional `--interval` flag
overrides the configured interval for that run.

Cleaning rules live in `config/settings.json` under `"cleaning"`.

Use `datake status --limit 20` to inspect more recent runs. The command reports
successful and failed runs from the SQLite history without modifying data.

The default supported input extensions are `.csv`, `.xlsx`, `.json`, `.jsonl`,
and `.parquet`. Excel files are read from their first worksheet. JSON files use
an array of objects, JSON Lines uses one object per line, and Parquet files use
their first table. Cleaned outputs use the `files.output_format` setting and
default to CSV:

```json
{
  "files": {
    "supported_extensions": [".csv", ".xlsx", ".json", ".jsonl", ".parquet"],
    "output_format": "parquet"
  }
}
```

Parquet support uses the `pyarrow` dependency installed by the project.
For large files copied into `data/input`, set `file_stability_seconds` so the
watcher waits until size and modification time stop changing before reading.

## REST connector

The REST connector performs a read-only HTTP GET for an approved JSON endpoint
and saves an array of records as a normal `.json` input file:

```bash
datake fetch https://api.example.com/products \
  --output data/input/products.json
datake validate data/input/products.json
datake clean data/input/products.json
```

Configure connector safety limits in `settings.json`:

```json
{
  "connectors": {
    "timeout_seconds": 15,
    "max_response_bytes": 10485760,
    "allowed_hosts": ["api.example.com"],
    "user_agent": "Datake/0.1"
  }
}
```

The connector accepts a top-level array or an array under `data`, `results`, or
`items`. It does not log in, bypass authentication, solve CAPTCHAs, scrape
paywalled content, or bypass robots rules. Use it only with sources that
explicitly permit automated access and configure `allowed_hosts` in production.

## Tests

```bash
pytest
```

## Web app and API

The web interface and FastAPI backend are served by the same application.
Start the local server from the project directory:

```bash
uvicorn datake.api:app --reload
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000) for the web app or
[`/docs`](http://127.0.0.1:8000/docs) for the interactive API reference. The
deployed app is available at
[datake-production.up.railway.app](https://datake-production.up.railway.app/).

The API supports file uploads and processing, reports and downloads, dashboard
data, job-listing search and management, and approved-source webhooks. Processing
runs in a background task; clients can poll `GET /jobs/{job_id}` until the job
is `completed` or `failed`. See the complete endpoint schemas in the API
reference.

Set `DATAKE_API_KEY` on the server to require an `X-API-Key` header for
protected application endpoints. `/health` remains public. The API key does
not restrict access to the web page itself; use an access proxy if the
interface needs to be private.

### Frontend development

Vite can run separately during frontend development:

```bash
cd frontend
npm install
npm run dev
```

Open [http://127.0.0.1:5173](http://127.0.0.1:5173). Vite proxies API requests
to the local FastAPI server on port `8000`. Run `npm run build` to build the
static frontend served by FastAPI in production.

## Deployment

The root `Dockerfile` builds the frontend and packages it with the FastAPI
service. Datake is deployed on Railway at
[https://datake-production.up.railway.app/](https://datake-production.up.railway.app/).

For a Railway deployment, mount a persistent volume at `/app/data` to retain
the SQLite database, uploaded files, job preferences, reports, and generated
data across redeployments. Configure `DATAKE_API_KEY` as a Railway service
variable if API-key protection is required. Application API endpoints can be
protected this way, but the web page and `/health` remain publicly reachable
unless an access-control layer is configured in front of the service.

## Implemented capabilities

Datake's implemented capabilities are grouped below by the project phases
that delivered them. The web app is deployed alongside the CLI and API.

### Phase 9 — Understand data before changing it (complete)

- The `profile` command now summarizes columns, missing values, duplicates,
  common values, numeric ranges, and a simple data-quality score.
- `profile` reports numeric IQR outliers and singleton categorical values as
  unusual values.
- `compare` reports added, removed, and changed rows. With `--key`, rows are
  matched by stable identifiers; without it, complete row values are compared.

The intended workflow is:

```text
profile -> validate -> dry-run -> clean -> compare -> publish
```

### Phase 10 — Support more formats (complete)

- JSON, JSON Lines, and Parquet are supported as inputs and outputs.
- CSV remains the default output format for compatibility.
- `files.output_format` selects `csv`, `json`, `jsonl`, or `parquet`.

Named validation and cleaning profiles are now supported. A profile can
override required columns, uniqueness, email and numeric rules, aliases, fills,
date handling, and row-removal behavior without duplicating the base settings.
Select one with `--profile NAME`; `datake profiles` lists available profiles.

For example:

```json
{
  "profiles": {
    "lenient_customer_import": {
      "validation": {
        "required_columns": ["customer_id"],
        "email_columns": []
      },
      "cleaning": {
        "drop_if_missing": ["customer_id"]
      }
    }
  }
}
```

The same profile selection is available to `watch --profile NAME`, so files
from an automated source use the same explicit rules as manual processing.

### Phase 11 — Reusable data rules (complete)

- Named rule profiles are loaded from `settings.json`.
- Validation and cleaning commands can select a profile.
- Automated watching can select a profile.
- Existing top-level `validation` and `cleaning` settings remain the default.

Reusable transformations are also supported in `cleaning` rules:

- Renaming and standardizing fields with `column_aliases` and `standardize_column_names`.
- Converting dates and numbers with the existing date, numeric, and constraint rules.
- Mapping categories with `category_mappings`.
- Filtering rows with `row_filters`.
- Joining a supported local tabular file with `join`.
- Aggregating rows with `summarize`.

Example:

```json
{
  "cleaning": {
    "category_mappings": {
      "status": { "A": "Active", "I": "Inactive" }
    },
    "row_filters": [
      { "column": "amount", "operator": "gte", "value": 0 }
    ],
    "join": {
      "file": "data/customer_segments.csv",
      "on": "customer_id",
      "how": "left"
    },
    "summarize": {
      "group_by": ["status"],
      "aggregations": { "amount": "sum" }
    }
  }
}
```

Supported row-filter operators are `eq`, `ne`, `gt`, `gte`, `lt`, `lte`, `in`,
`not_in`, `contains`, `not_null`, and `is_null`. Summary operations are `sum`,
`mean`, `min`, `max`, `count`, `nunique`, and `first`.

### Phase 12 — Collect data from other places (complete)

- REST/JSON and CSV URL connectors are implemented with host allowlisting,
  timeouts, response-size limits, and the existing validation/cleaning flow.
- Published Google Sheets can be collected through their CSV export URL.
- Read-only SQLite and PostgreSQL query connectors are available.
- SFTP and S3 object connectors use optional dependencies and environment-based
  credentials.
- `POST /webhooks/{source}` accepts JSON payloads and writes them into the
  normal input directory for validation and cleaning.
- All connectors produce normal Datake input files, so they share the same
  validation, cleaning, reporting, and history pipeline.

The general-purpose web connector is limited to explicitly approved structured
JSON or CSV endpoints; it does not scrape arbitrary web pages. Datake respects
source terms, robots rules, request limits, and privacy, and does not bypass
passwords, CAPTCHA systems, paywalls, or other security controls.

### Phase 13 — Deliver data to useful destinations (complete)

- `export` delivers cleaned datasets to SQLite tables, approved HTTP JSON APIs,
  and S3 objects.
- Existing local outputs remain available in CSV, Excel, JSON, or Parquet.

Database tables, cloud storage, and approved APIs are supported as destinations.
Destinations use explicit allowlisting and size limits where applicable.

This supports workflows such as:

```text
online shop -> Datake -> clean data -> company database
```

### Phase 14 — Run repeatable jobs automatically (complete)

Saved jobs can run on an interval or once on demand. Jobs process the normal
input directory and use the same cleaning, reporting, archive, quarantine, and
history behavior as `watch`.

- Job definitions are stored in `settings.json` under `"jobs"`.
- Jobs support retry counts, dry runs, cancellation, and persistent SQLite
  run history.
- Use `job status` to inspect attempts, processed-file counts, and outcomes.
- Jobs can optionally POST success, failure, and cancellation events to an
  approved webhook. Notification delivery failures are logged without changing
  the processing result.

Configure a webhook per job:

```json
{
  "name": "input_cleanup",
  "webhook_url": "https://hooks.example.test/datake",
  "notification_events": ["success", "failure"],
  "notification_retries": 2
}
```

Webhook hosts must be included in `connectors.allowed_hosts` when host
allowlisting is enabled. Direct email, Slack, and Teams notification adapters
are not currently included.

### Phase 15 — Backend API hardening (complete)

Expose Datake through a web backend so a website or another application can
use it. The current API supports file uploads, queued processing, persistent
metadata, and optional API-key protection:

```text
POST /files
POST /files/{file_id}/process
GET  /files/{file_id}/download
GET  /jobs/{job_id}
GET  /jobs/{job_id}/report
GET  /dashboard
GET  /jobs/preferences
GET  /jobs/sources/discover
GET  /jobs/listings
POST /jobs/listings/import
POST /jobs/listings
PATCH /jobs/listings/{listing_id}
DELETE /jobs/listings/{listing_id}
POST /jobs/scrape
POST /jobs/listings/export
POST /webhooks/{source}
```

Processing runs in the background so a web request does not need to wait for
completion. API metadata is persisted in SQLite, and optional `DATAKE_API_KEY`
protection is available for non-health endpoints. Collection connectors and
repeatable jobs remain available through their dedicated CLI workflows.

### Phase 16 — Reports, dashboards, and privacy (complete)

Reports now include conservative, name-based privacy metadata without copying
cell values. The API also exposes `GET /dashboard`, which returns aggregate
processing totals, recent quality metrics, rejected-row counts, and detected
sensitive column names for a dashboard client.

```text
GET /dashboard
```

Likely personal-data columns are classified as email, phone, name, or address.
This detection is intentionally metadata-only and should be reviewed before
making privacy decisions.

Reports and dashboards can show:

- Sales or other business summaries.
- Processing history.
- Quality scores over time.
- Rejected-row trends.
- Changes between runs.
- Failed jobs and warnings.

Privacy detection is based on column names only. It does not inspect, hide, or
hash cell values and is not a substitute for access controls or a privacy
compliance review. Cleaning remains governed by explicit, repeatable rules.

### Phase 17 — Job search and application checklist (complete)

Datake includes a local, review-first job-search workflow using approved CSV,
JSON, or JSON Lines feeds. It does not bypass logins, CAPTCHA systems, paywalls,
or other security controls.

The implemented workflow is:

```text
approved job sources -> find matching jobs -> remove duplicates
-> track applications -> export an Excel checklist
```

Supported features include:

- Search by job title, location, remote status, salary, skills, and posting date.
- Remove duplicate job listings and remember jobs already reviewed.
- Score or group jobs against user preferences.
- Track application status, deadlines, follow-ups, interviews, and notes.
- Export sheets for job matches, application tasks, applications, and a summary.
- Add reminders without automatically submitting applications.

Import a feed and deduplicate listings:

```bash
datake jobs import data/jobs.json
datake jobs list
```

Configure preference matching in `config/settings.json`:

```json
{
  "job_search": {
    "titles": ["data analyst", "python developer"],
    "title_match_mode": "similar",
    "locations": ["remote", "ho chi minh"],
    "skills": ["python", "sql", "pandas"],
    "keywords": ["analytics", "automation"],
    "remote_only": false
  }
}
```

Datake scores imported listings from 0–100, sorts the highest matches first,
and includes the match score and reasons in the API, CLI, frontend, and Excel
export. Scoring is deterministic and does not automatically submit applications.

Open the frontend **Settings** page to edit job titles, locations, skills,
keywords, remote preference, title matching mode, minimum match score, and
approved source URLs. Use **Find a company careers page** to search public web
results by company name. Public HTTPS career URLs can be saved as sources and
scraped using a best-effort parser for structured `JobPosting` data and common
job-link markup. Nokia and Danfoss also use dedicated adapters. Results vary by
career-site platform; if a page cannot be parsed, scraping reports that rather
than silently ignoring the source.
Company names are searched using DuckDuckGo. If its result page is blocked or
empty, Datake falls back to the official website listed by Wikidata and checks
that homepage for career links. Danfoss has a verified career-page shortcut.
Search failures are reported instead of shown as empty results. Title matching
is case-insensitive and only searches job
titles. **Exact title matching** requires the entered phrase to appear as a
phrase; with it unchecked, **similar** matching allows reordered words, common
plurals, and close spelling differences. Matching title preferences also filter
out listings that do not match any entered title.
Settings edited in the frontend are stored in SQLite and take effect after
saving. Source filtering can hide listings below the selected match score.
Configure `job_search.sources` for defaults or initial setup. Nokia Finland is
included by default:

```json
{
  "job_search": {
    "sources": [
      "https://jobs.nokia.com/en/sites/CX_1/jobs?location=Finland&locationId=300000000471640&locationLevel=country&mode=location"
    ]
  }
}
```

Use `datake jobs scrape` or `POST /jobs/scrape` to retrieve the configured
public listings. Nokia uses its public Oracle recruiting API; Danfoss uses its
public SuccessFactors job-search endpoint and retrieves up to 100 matches per
run. Other public HTTPS pages use the best-effort parser, which can read
structured `JobPosting` data and common job links but cannot guarantee support
for every dynamic career portal. Requests are restricted to public HTTPS
hosts, redirects to private hosts are rejected, and page downloads are capped.

Track a listing manually:

```bash
datake jobs update LISTING_ID --status applied --notes "Sent CV"
datake jobs list --status applied
```

Export the current checklist:

```bash
datake jobs export --output data/job-checklist.xlsx
```

The checklist is stored in the configured SQLite history database and contains
job matches plus a status summary. Supported statuses are `new`, `reviewed`,
`applied`, `interview`, and `rejected`. The user should review and submit
applications themselves; Datake does not automatically apply.
