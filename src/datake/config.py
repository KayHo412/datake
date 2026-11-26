"""Load application settings from JSON.

Configuration lives outside the code so paths, encodings, and later
business rules can change without editing Python modules.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class ConfigError(Exception):
    """Raised when settings cannot be found or parsed."""


@dataclass(frozen=True)
class ValidationSettings:
    """Configurable quality checks applied after a file is read."""

    required_columns: tuple[str, ...]
    date_columns: tuple[str, ...]
    numeric_columns: tuple[str, ...]
    unique_columns: tuple[str, ...]
    email_columns: tuple[str, ...]
    numeric_constraints: dict[str, dict[str, float]]
    max_examples: int


@dataclass(frozen=True)
class CleaningSettings:
    """Configurable transforms applied to a copy of the data."""

    standardize_column_names: bool
    column_aliases: dict[str, str]
    fill_values: dict[str, Any]
    drop_if_missing: tuple[str, ...]
    drop_duplicates: bool
    duplicate_subset: tuple[str, ...]
    duplicate_keep: str
    date_format: str
    drop_invalid_dates: bool
    coerce_numeric: bool
    drop_invalid_numeric: bool
    clamp_numeric: bool
    drop_invalid_emails: bool
    category_mappings: dict[str, dict[str, Any]]
    row_filters: tuple[dict[str, Any], ...]
    summarize: dict[str, Any]
    join: dict[str, Any]


@dataclass(frozen=True)
class JobPreferences:
    """Review-first preferences used to score imported job listings."""

    titles: tuple[str, ...]
    locations: tuple[str, ...]
    skills: tuple[str, ...]
    keywords: tuple[str, ...]
    remote_only: bool
    title_match_mode: str = "similar"
    sources: tuple[str, ...] = ()
    minimum_score: int = 0


@dataclass(frozen=True)
class JobSettings:
    """A repeatable automation job definition."""

    name: str
    interval: float
    retries: int
    profile: str | None
    enabled: bool
    webhook_url: str | None
    notification_events: tuple[str, ...]
    notification_retries: int


@dataclass(frozen=True)
class Settings:
    """Typed view of config/settings.json."""

    project_root: Path
    input_dir: Path
    processed_dir: Path
    reports_dir: Path
    log_file: Path
    archive_dir: Path
    quarantine_dir: Path
    history_db: Path
    watch_interval: float
    file_stability_seconds: float
    supported_extensions: tuple[str, ...]
    output_format: str
    profile_name: str | None
    available_profiles: tuple[str, ...]
    connector_timeout: float
    connector_max_bytes: int
    connector_allowed_hosts: tuple[str, ...]
    connector_user_agent: str
    csv_encodings: tuple[str, ...]
    csv_delimiter: str | None
    log_level: str
    validation: ValidationSettings
    cleaning: CleaningSettings
    jobs: tuple[JobSettings, ...]
    job_preferences: JobPreferences

    @property
    def config_path(self) -> Path:
        return self.project_root / "config" / "settings.json"


def find_project_root(start: Path | None = None) -> Path:
    """Walk upward from *start* (or the current directory) to find config/."""
    current = (start or Path.cwd()).resolve()
    for candidate in [current, *current.parents]:
        if (candidate / "config" / "settings.json").is_file():
            return candidate
    raise ConfigError(
        "Could not find config/settings.json. Run Datake from the project "
        "directory or pass --config."
    )


def load_settings(
    config_path: Path | None = None,
    profile: str | None = None,
) -> Settings:
    """Read JSON settings and resolve relative paths against the project root."""
    if config_path is None:
        project_root = find_project_root()
        config_path = project_root / "config" / "settings.json"
    else:
        config_path = config_path.resolve()
        if not config_path.is_file():
            raise ConfigError(f"Config file not found: {config_path}")
        project_root = config_path.parent.parent

    try:
        raw: dict[str, Any] = json.loads(config_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"Invalid JSON in {config_path}: {exc}") from exc

    paths = raw.get("paths", {})
    files = raw.get("files", {})
    csv_options = raw.get("csv", {})
    logging_options = raw.get("logging", {})
    connector_options = raw.get("connectors", {})
    jobs_raw = raw.get("jobs") or []
    if not isinstance(jobs_raw, list):
        raise ConfigError("jobs must be an array")
    jobs = tuple(_load_job(item) for item in jobs_raw)

    def resolve(key: str, default: str) -> Path:
        value = Path(paths.get(key, default))
        return value if value.is_absolute() else project_root / value

    delimiter = csv_options.get("delimiter")
    encodings = csv_options.get("encodings") or ["utf-8"]
    extensions = files.get("supported_extensions") or [".csv"]
    output_format = str(files.get("output_format", "csv")).lower().lstrip(".")
    profiles = raw.get("profiles") or {}
    if not isinstance(profiles, dict):
        raise ConfigError("profiles must be an object")
    if profile is not None and profile not in profiles:
        available = ", ".join(sorted(profiles)) or "none"
        raise ConfigError(
            f"Unknown profile {profile!r}. Available profiles: {available}"
        )
    selected_profile = profiles.get(profile, {}) if profile else {}
    if not isinstance(selected_profile, dict):
        raise ConfigError(f"Profile {profile!r} must be an object")
    validation_raw = _merge_rules(
        raw.get("validation", {}),
        selected_profile.get("validation", {}),
        "validation",
    )
    constraints_raw = validation_raw.get("numeric_constraints") or {}
    numeric_constraints = {
        column: {key: float(value) for key, value in bounds.items()}
        for column, bounds in constraints_raw.items()
    }

    automation_raw = raw.get("automation", {})
    watch_interval = float(automation_raw.get("watch_interval", 5))
    file_stability_seconds = float(automation_raw.get("file_stability_seconds", 0))
    if watch_interval <= 0:
        raise ConfigError("automation.watch_interval must be greater than zero")
    if file_stability_seconds < 0:
        raise ConfigError("automation.file_stability_seconds cannot be negative")
    if not extensions:
        raise ConfigError("files.supported_extensions must not be empty")
    if output_format not in {"csv", "json", "jsonl", "parquet"}:
        raise ConfigError(
            "files.output_format must be one of: csv, json, jsonl, parquet"
        )
    connector_timeout = float(connector_options.get("timeout_seconds", 15))
    connector_max_bytes = int(
        connector_options.get("max_response_bytes", 10 * 1024 * 1024)
    )
    if connector_timeout <= 0 or connector_max_bytes <= 0:
        raise ConfigError("Connector timeout and response limit must be positive")

    return Settings(
        project_root=project_root,
        input_dir=resolve("input_dir", "data/input"),
        processed_dir=resolve("processed_dir", "data/processed"),
        reports_dir=resolve("reports_dir", "data/reports"),
        log_file=resolve("log_file", "logs/datake.log"),
        archive_dir=resolve("archive_dir", "data/archive"),
        quarantine_dir=resolve("quarantine_dir", "data/quarantine"),
        history_db=resolve("history_db", "data/datake.db"),
        watch_interval=watch_interval,
        file_stability_seconds=file_stability_seconds,
        supported_extensions=tuple(ext.lower() for ext in extensions),
        output_format=output_format,
        csv_encodings=tuple(encodings),
        csv_delimiter=str(delimiter) if delimiter else None,
        log_level=str(logging_options.get("level", "INFO")).upper(),
        validation=ValidationSettings(
            required_columns=tuple(validation_raw.get("required_columns") or ()),
            date_columns=tuple(validation_raw.get("date_columns") or ()),
            numeric_columns=tuple(validation_raw.get("numeric_columns") or ()),
            unique_columns=tuple(validation_raw.get("unique_columns") or ()),
            email_columns=tuple(validation_raw.get("email_columns") or ()),
            numeric_constraints=numeric_constraints,
            max_examples=int(validation_raw.get("max_examples") or 5),
        ),
        cleaning=_load_cleaning(
            _merge_rules(
                raw.get("cleaning", {}),
                selected_profile.get("cleaning", {}),
                "cleaning",
            ),
            validation_raw,
        ),
        jobs=jobs,
        job_preferences=_load_job_preferences(raw.get("job_search") or {}),
        profile_name=profile,
        available_profiles=tuple(sorted(profiles)),
        connector_timeout=connector_timeout,
        connector_max_bytes=connector_max_bytes,
        connector_allowed_hosts=tuple(
            str(host).lower()
            for host in (connector_options.get("allowed_hosts") or ())
        ),
        connector_user_agent=str(
            connector_options.get("user_agent", "Datake/0.1")
        ),
    )


def _load_job_preferences(raw: Any) -> JobPreferences:
    if not isinstance(raw, dict):
        raise ConfigError("job_search must be an object")

    def strings(key: str) -> tuple[str, ...]:
        value = raw.get(key) or ()
        if not isinstance(value, (list, tuple)):
            raise ConfigError(f"job_search.{key} must be an array")
        return tuple(str(item).strip().lower() for item in value if str(item).strip())

    title_match_mode = str(raw.get("title_match_mode", "similar")).lower()
    if title_match_mode not in {"exact", "similar"}:
        raise ConfigError("job_search.title_match_mode must be 'exact' or 'similar'")

    return JobPreferences(
        titles=strings("titles"),
        title_match_mode=title_match_mode,
        locations=strings("locations"),
        skills=strings("skills"),
        keywords=strings("keywords"),
        remote_only=bool(raw.get("remote_only", False)),
        sources=tuple(
            str(source)
            for source in (raw.get("sources") or ())
            if isinstance(source, str) and str(source).strip()
        ),
        minimum_score=max(0, min(100, int(raw.get("minimum_score", 0)))),
    )


def _load_job(raw: Any) -> JobSettings:
    if not isinstance(raw, dict) or not raw.get("name"):
        raise ConfigError("Each job requires a name")
    name = str(raw["name"])
    interval = float(raw.get("interval_seconds", 60))
    retries = int(raw.get("retries", 0))
    notification_retries = int(raw.get("notification_retries", 0))
    if interval <= 0 or retries < 0 or notification_retries < 0:
        raise ConfigError(f"Job {name!r} has invalid interval or retries")
    events = raw.get("notification_events") or ["success", "failure", "cancelled"]
    if not isinstance(events, list) or any(
        event not in {"success", "failure", "cancelled"} for event in events
    ):
        raise ConfigError(
            f"Job {name!r} notification_events must contain only "
            "success, failure, or cancelled"
        )
    return JobSettings(
        name=name,
        interval=interval,
        retries=retries,
        profile=str(raw["profile"]) if raw.get("profile") else None,
        enabled=bool(raw.get("enabled", True)),
        webhook_url=str(raw["webhook_url"]) if raw.get("webhook_url") else None,
        notification_events=tuple(str(event) for event in events),
        notification_retries=notification_retries,
    )


def _merge_rules(
    base: Any,
    overrides: Any,
    section: str,
) -> dict[str, Any]:
    if not isinstance(base, dict) or not isinstance(overrides, dict):
        raise ConfigError(f"{section} rules must be objects")
    merged = dict(base)
    for key, value in overrides.items():
        if key == "numeric_constraints" and isinstance(value, dict):
            constraints = dict(merged.get(key) or {})
            constraints.update(value)
            merged[key] = constraints
        else:
            merged[key] = value
    return merged


def _load_cleaning(
    cleaning_raw: dict[str, Any],
    validation_raw: dict[str, Any],
) -> CleaningSettings:
    aliases = {
        str(old): str(new)
        for old, new in (cleaning_raw.get("column_aliases") or {}).items()
    }
    fill_values = dict(cleaning_raw.get("fill_values") or {})
    drop_if_missing = cleaning_raw.get("drop_if_missing")
    if drop_if_missing is None:
        drop_if_missing = validation_raw.get("required_columns") or ()
    subset = cleaning_raw.get("duplicate_subset")
    if subset is None:
        subset = validation_raw.get("unique_columns") or ()

    return CleaningSettings(
        standardize_column_names=bool(
            cleaning_raw.get("standardize_column_names", True)
        ),
        column_aliases=aliases,
        fill_values=fill_values,
        drop_if_missing=tuple(drop_if_missing),
        drop_duplicates=bool(cleaning_raw.get("drop_duplicates", True)),
        duplicate_subset=tuple(subset),
        duplicate_keep=str(cleaning_raw.get("duplicate_keep") or "first"),
        date_format=str(cleaning_raw.get("date_format") or "%Y-%m-%d"),
        drop_invalid_dates=bool(cleaning_raw.get("drop_invalid_dates", True)),
        coerce_numeric=bool(cleaning_raw.get("coerce_numeric", True)),
        drop_invalid_numeric=bool(cleaning_raw.get("drop_invalid_numeric", True)),
        clamp_numeric=bool(cleaning_raw.get("clamp_numeric", True)),
        drop_invalid_emails=bool(cleaning_raw.get("drop_invalid_emails", True)),
        category_mappings={
            str(column): dict(mapping)
            for column, mapping in (cleaning_raw.get("category_mappings") or {}).items()
            if isinstance(mapping, dict)
        },
        row_filters=tuple(
            rule
            for rule in (cleaning_raw.get("row_filters") or ())
            if isinstance(rule, dict)
        ),
        summarize=(
            dict(cleaning_raw["summarize"])
            if isinstance(cleaning_raw.get("summarize"), dict)
            else {}
        ),
        join=(
            dict(cleaning_raw["join"])
            if isinstance(cleaning_raw.get("join"), dict)
            else {}
        ),
    )
