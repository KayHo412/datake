"""Transform a DataFrame copy using configured cleaning rules.

Original files on disk are never touched. Every drop or fill is recorded
in ``CleanResult.actions`` so data is not discarded silently.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from datake.config import Settings
from datake.file_reader import read_file
from datake.validator import EMAIL_PATTERN, missing_mask

logger = logging.getLogger(__name__)

NON_WORD = re.compile(r"[^\w]+", flags=re.UNICODE)
MULTI_UNDERSCORE = re.compile(r"_+")


@dataclass
class CleanResult:
    """Cleaned table plus an audit trail of what changed."""

    dataframe: pd.DataFrame
    rows_in: int
    rows_out: int
    column_names: list[str] = field(default_factory=list)
    actions: list[str] = field(default_factory=list)
    rejected_dataframe: pd.DataFrame = field(default_factory=pd.DataFrame)


def clean_dataframe(dataframe: pd.DataFrame, settings: Settings) -> CleanResult:
    """Return a cleaned copy of *dataframe* according to ``settings.cleaning``."""
    working = dataframe.copy()
    actions: list[str] = []
    rejected: list[pd.DataFrame] = []
    rows_in = len(working)
    rules = settings.cleaning

    _blank_strings_to_na(working)

    if rules.standardize_column_names or rules.column_aliases:
        working = _standardize_columns(working, settings, actions)

    if rules.coerce_numeric:
        working = _coerce_numeric(working, settings, actions, rejected)
    working = _normalize_dates(working, settings, actions, rejected)

    if rules.drop_invalid_emails:
        working = _drop_invalid_emails(working, settings, actions, rejected)

    _fill_missing(working, settings, actions)
    working = _drop_missing_required(working, settings, actions, rejected)

    if rules.drop_duplicates:
        working = _drop_duplicates(working, settings, actions, rejected)

    working = _apply_category_mappings(working, settings, actions)
    working = _apply_row_filters(working, settings, actions, rejected)
    working = _apply_join(working, settings, actions)
    working = _apply_summary(working, settings, actions)

    _downcast_whole_numbers(working, settings)
    working = working.reset_index(drop=True)
    result = CleanResult(
        dataframe=working,
        rows_in=rows_in,
        rows_out=len(working),
        column_names=[str(column) for column in working.columns],
        actions=actions,
        rejected_dataframe=(
            pd.concat(rejected, ignore_index=True)
            if rejected
            else pd.DataFrame(columns=[*working.columns, "rejection_reason"])
        ),
    )
    logger.info(
        "Cleaned dataset: %s rows in, %s rows out, %s actions",
        result.rows_in,
        result.rows_out,
        len(actions),
    )
    return result


def standardize_column_name(name: str, aliases: dict[str, str]) -> str:
    """Map a header to snake_case, honoring explicit aliases first."""
    stripped = str(name).strip()
    if name in aliases:
        return aliases[str(name)]
    if stripped in aliases:
        return aliases[stripped]

    text = stripped.lower().replace(" ", "_")
    text = NON_WORD.sub("_", text)
    text = MULTI_UNDERSCORE.sub("_", text).strip("_")
    if text and text[0].isdigit():
        text = f"col_{text}"
    return text or "unnamed"


def _blank_strings_to_na(dataframe: pd.DataFrame) -> None:
    for column in dataframe.columns:
        series = dataframe[column]
        if series.dtype == object or str(series.dtype) == "string":
            mask = missing_mask(series)
            dataframe.loc[mask, column] = pd.NA


def _standardize_columns(
    dataframe: pd.DataFrame,
    settings: Settings,
    actions: list[str],
) -> pd.DataFrame:
    aliases = settings.cleaning.column_aliases
    new_names: list[str] = []
    used: dict[str, int] = {}
    renamed: list[str] = []

    for original in dataframe.columns:
        candidate = standardize_column_name(str(original), aliases)
        count = used.get(candidate, 0) + 1
        used[candidate] = count
        final = candidate if count == 1 else f"{candidate}_{count}"
        new_names.append(final)
        if final != str(original):
            renamed.append(f"{original!r} -> {final!r}")

    dataframe.columns = new_names
    if renamed:
        actions.append("Renamed columns: " + "; ".join(renamed))
    return dataframe


def _without_rows(
    dataframe: pd.DataFrame,
    mask: pd.Series,
    rejected: list[pd.DataFrame],
    reason: str,
) -> pd.DataFrame:
    if not bool(mask.any()):
        return dataframe
    removed = dataframe.loc[mask].copy()
    removed["rejection_reason"] = reason
    rejected.append(removed)
    return dataframe.loc[~mask].copy()


def _coerce_numeric(
    dataframe: pd.DataFrame,
    settings: Settings,
    actions: list[str],
    rejected: list[pd.DataFrame],
) -> pd.DataFrame:
    rules = settings.cleaning
    constraints = settings.validation.numeric_constraints
    for column in settings.validation.numeric_columns:
        if column not in dataframe.columns:
            continue
        parsed = pd.to_numeric(dataframe[column], errors="coerce")
        invalid = parsed.isna() & ~missing_mask(dataframe[column])
        invalid_count = int(invalid.sum())
        if rules.drop_invalid_numeric and invalid_count:
            dataframe = _without_rows(
                dataframe, invalid, rejected, f"non-numeric {column}"
            )
            parsed = parsed.loc[dataframe.index]
            actions.append(
                f"Dropped {invalid_count} row(s) with non-numeric {column!r}"
            )
        dataframe[column] = parsed
        if rules.clamp_numeric and column in constraints:
            bounds = constraints[column]
            if "min" in bounds:
                below = dataframe[column].notna() & (dataframe[column] < bounds["min"])
                count = int(below.sum())
                if count:
                    dataframe.loc[below, column] = bounds["min"]
                    actions.append(
                        f"Clamped {count} value(s) in {column!r} up to {bounds['min']}"
                    )
            if "max" in bounds:
                above = dataframe[column].notna() & (dataframe[column] > bounds["max"])
                count = int(above.sum())
                if count:
                    dataframe.loc[above, column] = bounds["max"]
                    actions.append(
                        f"Clamped {count} value(s) in {column!r} "
                        f"down to {bounds['max']}"
                    )
    return dataframe


def _normalize_dates(
    dataframe: pd.DataFrame,
    settings: Settings,
    actions: list[str],
    rejected: list[pd.DataFrame],
) -> pd.DataFrame:
    rules = settings.cleaning
    for column in settings.validation.date_columns:
        if column not in dataframe.columns:
            continue
        parsed = pd.to_datetime(dataframe[column], errors="coerce")
        invalid = parsed.isna() & ~missing_mask(dataframe[column])
        invalid_count = int(invalid.sum())
        if rules.drop_invalid_dates and invalid_count:
            dataframe = _without_rows(
                dataframe, invalid, rejected, f"invalid date in {column}"
            )
            parsed = parsed.loc[dataframe.index]
            actions.append(
                f"Dropped {invalid_count} row(s) with invalid dates in {column!r}"
            )
        formatted = parsed.dt.strftime(rules.date_format)
        dataframe = dataframe.copy()
        dataframe[column] = formatted.where(parsed.notna(), pd.NA)
        actions.append(f"Normalized dates in {column!r} to {rules.date_format}")
    return dataframe


def _drop_invalid_emails(
    dataframe: pd.DataFrame,
    settings: Settings,
    actions: list[str],
    rejected: list[pd.DataFrame],
) -> pd.DataFrame:
    for column in settings.validation.email_columns:
        if column not in dataframe.columns:
            continue
        present = ~missing_mask(dataframe[column])
        text = dataframe[column].astype("string").str.strip()
        invalid = present & ~text.str.match(EMAIL_PATTERN.pattern, na=False)
        count = int(invalid.sum())
        if count == 0:
            continue
        dataframe = _without_rows(
            dataframe, invalid, rejected, f"invalid email in {column}"
        )
        actions.append(f"Dropped {count} row(s) with invalid email in {column!r}")
    return dataframe


def _fill_missing(
    dataframe: pd.DataFrame,
    settings: Settings,
    actions: list[str],
) -> None:
    for column, value in settings.cleaning.fill_values.items():
        if column not in dataframe.columns:
            continue
        mask = missing_mask(dataframe[column])
        count = int(mask.sum())
        if count == 0:
            continue
        dataframe.loc[mask, column] = value
        actions.append(f"Filled {count} missing value(s) in {column!r} with {value!r}")


def _drop_missing_required(
    dataframe: pd.DataFrame,
    settings: Settings,
    actions: list[str],
    rejected: list[pd.DataFrame],
) -> pd.DataFrame:
    columns = [
        column
        for column in settings.cleaning.drop_if_missing
        if column in dataframe.columns
    ]
    if not columns:
        return dataframe
    mask = pd.Series(False, index=dataframe.index)
    for column in columns:
        mask = mask | missing_mask(dataframe[column])
    count = int(mask.sum())
    if count == 0:
        return dataframe
    dataframe = _without_rows(
        dataframe, mask, rejected, "missing required column"
    )
    joined = ", ".join(columns)
    actions.append(f"Dropped {count} row(s) missing required column(s): {joined}")
    return dataframe


def _drop_duplicates(
    dataframe: pd.DataFrame,
    settings: Settings,
    actions: list[str],
    rejected: list[pd.DataFrame],
) -> pd.DataFrame:
    subset = [
        column
        for column in settings.cleaning.duplicate_subset
        if column in dataframe.columns
    ] or None
    keep = settings.cleaning.duplicate_keep
    duplicated = dataframe.duplicated(subset=subset, keep=keep)
    count = int(duplicated.sum())
    if count == 0:
        return dataframe
    dataframe = _without_rows(dataframe, duplicated, rejected, "duplicate row")
    target = ", ".join(subset) if subset else "all columns"
    actions.append(f"Dropped {count} duplicate row(s) using {target}")
    return dataframe


def _downcast_whole_numbers(dataframe: pd.DataFrame, settings: Settings) -> None:
    """Keep whole-number IDs as integers after missing values created floats."""
    for column in settings.validation.unique_columns:
        if column not in dataframe.columns:
            continue
        numeric = pd.to_numeric(dataframe[column], errors="coerce")
        if numeric.isna().any():
            continue
        fractional = numeric % 1
        if not bool((fractional == 0).all()):
            continue
        dataframe[column] = numeric.astype("int64")


def _apply_category_mappings(
    dataframe: pd.DataFrame,
    settings: Settings,
    actions: list[str],
) -> pd.DataFrame:
    """Replace configured category values without changing other values."""
    working = dataframe.copy()
    for column, mapping in settings.cleaning.category_mappings.items():
        if column not in working.columns:
            continue
        converted = 0

        def replace(value: object) -> object:
            nonlocal converted
            if pd.isna(value):
                return value
            replacement = mapping.get(str(value), value)
            if replacement != value:
                converted += 1
            return replacement

        working[column] = working[column].map(replace)
        if converted:
            actions.append(
                f"Mapped {converted} value(s) in {column!r} using category rules"
            )
    return working


def _apply_row_filters(
    dataframe: pd.DataFrame,
    settings: Settings,
    actions: list[str],
    rejected: list[pd.DataFrame],
) -> pd.DataFrame:
    """Keep rows matching configured predicates; dropped rows are audited."""
    working = dataframe
    for rule in settings.cleaning.row_filters:
        column = str(rule.get("column", ""))
        if not column or column not in working.columns:
            continue
        operator = str(rule.get("operator", "eq")).lower()
        value = rule.get("value")
        series = working[column]

        if operator in {"eq", "equals"}:
            mask = series.astype("string") == str(value)
        elif operator in {"ne", "not_equals"}:
            mask = series.astype("string") != str(value)
        elif operator == "gt":
            mask = pd.to_numeric(series, errors="coerce") > float(value)
        elif operator == "gte":
            mask = pd.to_numeric(series, errors="coerce") >= float(value)
        elif operator == "lt":
            mask = pd.to_numeric(series, errors="coerce") < float(value)
        elif operator == "lte":
            mask = pd.to_numeric(series, errors="coerce") <= float(value)
        elif operator in {"in", "is_in"}:
            choices = value if isinstance(value, list) else [value]
            mask = series.astype("string").isin([str(item) for item in choices])
        elif operator in {"not_in", "is_not_in"}:
            choices = value if isinstance(value, list) else [value]
            mask = ~series.astype("string").isin([str(item) for item in choices])
        elif operator == "contains":
            mask = series.astype("string").str.contains(str(value), na=False)
        elif operator in {"not_null", "notna"}:
            mask = series.notna()
        elif operator in {"is_null", "isna"}:
            mask = series.isna()
        else:
            continue

        dropped = (~mask).fillna(True)
        count = int(dropped.sum())
        if count:
            working = _without_rows(
                working,
                dropped,
                rejected,
                f"row filter: {column} {operator} {value!r}",
            )
            actions.append(
                f"Filtered out {count} row(s) where {column!r} {operator} {value!r}"
            )
    return working.reset_index(drop=True)


def _apply_join(
    dataframe: pd.DataFrame,
    settings: Settings,
    actions: list[str],
) -> pd.DataFrame:
    """Join an approved local tabular file configured in the cleaning rules."""
    join = settings.cleaning.join
    if not join:
        return dataframe
    source = join.get("file") or join.get("path")
    if not source:
        raise ValueError("cleaning.join requires 'file' or 'path'")

    source_path = Path(str(source)).expanduser()
    if not source_path.is_absolute():
        source_path = settings.project_root / source_path
    result = read_file(source_path, settings)
    if not result.succeeded or result.dataframe is None:
        raise ValueError(result.error or f"Could not read join file: {source_path}")

    left_on = join.get("left_on")
    right_on = join.get("right_on")
    if left_on and right_on:
        merged = dataframe.merge(
            result.dataframe,
            how=str(join.get("how", "left")),
            left_on=left_on,
            right_on=right_on,
            suffixes=tuple(join.get("suffixes", ["_left", "_right"])),
        )
        join_label = f"{left_on!r} to {right_on!r}"
    else:
        on = join.get("on")
        if not on:
            raise ValueError("cleaning.join requires 'on' or 'left_on' + 'right_on'")
        merged = dataframe.merge(
            result.dataframe,
            how=str(join.get("how", "left")),
            on=on,
            suffixes=tuple(join.get("suffixes", ["_left", "_right"])),
        )
        join_label = repr(on)
    actions.append(f"Joined local file {source_path.name!r} on {join_label}")
    return merged


def _apply_summary(
    dataframe: pd.DataFrame,
    settings: Settings,
    actions: list[str],
) -> pd.DataFrame:
    """Optionally aggregate rows using configured pandas operations."""
    summary = settings.cleaning.summarize
    if not summary:
        return dataframe
    group_by = summary.get("group_by") or []
    aggregations = summary.get("aggregations") or {}
    if not isinstance(aggregations, dict):
        raise ValueError("cleaning.summarize.aggregations must be an object")

    valid_aggregations = {
        column: operation
        for column, operation in aggregations.items()
        if column in dataframe.columns
        and operation in {"sum", "mean", "min", "max", "count", "nunique", "first"}
    }
    if not valid_aggregations:
        raise ValueError("cleaning.summarize has no valid aggregations")

    groups = [
        column
        for column in group_by
        if isinstance(column, str) and column in dataframe.columns
    ]
    if groups:
        summarized = (
            dataframe.groupby(groups, dropna=False)
            .agg(valid_aggregations)
            .reset_index()
        )
    else:
        summarized = dataframe.agg(valid_aggregations).to_frame().T

    if groups:
        rename_columns = {
            column: f"{column}_{operation}"
            for column, operation in valid_aggregations.items()
            if column in summarized.columns
        }
        summarized = summarized.rename(columns=rename_columns)

    if isinstance(summarized.columns, pd.MultiIndex):
        summarized.columns = [
            str(column) if operation == "" else f"{column}_{operation}"
            for column, operation in summarized.columns
        ]
    actions.append("Summarized rows using configured aggregation rules")
    return summarized
