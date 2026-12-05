"""Configuration parsing and validation for Reconciliation Checker."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

DEFAULT_CRITICAL_CONTROLS: tuple[str, ...] = (
    "C2",
    "C3",
    "C4",
    "C6",
    "C7",
    "C8",
)


class ConfigError(ValueError):
    """Raised when the YAML configuration file is missing or invalid."""


@dataclass(frozen=True)
class AmountColumns:
    """Amount column names in source and target datasets before mapping."""

    source: str
    target: str


@dataclass(frozen=True)
class DateColumns:
    """Optional date column names in source and target datasets."""

    source: str | None = None
    target: str | None = None


@dataclass(frozen=True)
class ColumnMappings:
    """Column rename mappings applied to source and target datasets."""

    source: dict[str, str] = field(default_factory=dict)
    target: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ReconConfig:
    """Validated reconciliation configuration."""

    keys: list[str]
    amount_column: AmountColumns
    date_column: DateColumns = field(default_factory=DateColumns)
    tolerance: float = 0.01
    column_mappings: ColumnMappings = field(default_factory=ColumnMappings)
    case_mode: str = "upper"
    chunk_size: int = 250_000
    decimal_separator: str = "."
    thousands_separator: str = ","
    max_unmatched_pct: float | None = None
    max_mismatch_pct: float | None = None
    critical_controls: frozenset[str] = field(
        default_factory=lambda: frozenset(DEFAULT_CRITICAL_CONTROLS)
    )
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def canonical_amount_source(self) -> str:
        """Return the source amount column name after column mapping."""
        return self.column_mappings.source.get(
            self.amount_column.source, self.amount_column.source
        )

    @property
    def canonical_amount_target(self) -> str:
        """Return the target amount column name after column mapping."""
        return self.column_mappings.target.get(
            self.amount_column.target, self.amount_column.target
        )

    @property
    def canonical_date_source(self) -> str | None:
        """Return the source date column name after column mapping."""
        if not self.date_column.source:
            return None
        return self.column_mappings.source.get(
            self.date_column.source, self.date_column.source
        )

    @property
    def canonical_date_target(self) -> str | None:
        """Return the target date column name after column mapping."""
        if not self.date_column.target:
            return None
        return self.column_mappings.target.get(
            self.date_column.target, self.date_column.target
        )


def _parse_keys(raw_keys: Any) -> list[str]:
    """Validate and normalize the key column list."""
    if isinstance(raw_keys, str):
        keys = [raw_keys.strip()]
    elif isinstance(raw_keys, list) and all(isinstance(k, str) for k in raw_keys):
        keys = [k.strip() for k in raw_keys]
    else:
        raise ConfigError(
            "'keys' must be a non-empty string or list of column name strings."
        )

    keys = [k for k in keys if k]
    if not keys:
        raise ConfigError("'keys' must contain at least one non-empty column name.")
    if len(set(keys)) != len(keys):
        raise ConfigError(f"'keys' contains duplicate column names: {keys}")
    return keys


def _parse_side_columns(
    raw_value: Any, field_name: str, required: bool
) -> tuple[str | None, str | None]:
    """Parse a column specification that can be a string or {source, target} mapping."""
    if raw_value is None:
        if required:
            raise ConfigError(f"Missing required configuration field: '{field_name}'.")
        return None, None

    if isinstance(raw_value, str):
        cleaned = raw_value.strip()
        if not cleaned:
            if required:
                raise ConfigError(f"'{field_name}' must not be empty.")
            return None, None
        return cleaned, cleaned

    if isinstance(raw_value, dict):
        src = raw_value.get("source")
        tgt = raw_value.get("target")
        src_clean = src.strip() if isinstance(src, str) and src.strip() else None
        tgt_clean = tgt.strip() if isinstance(tgt, str) and tgt.strip() else None
        if required and (not src_clean or not tgt_clean):
            raise ConfigError(
                f"'{field_name}' mapping must define non-empty 'source' and 'target' strings."
            )
        return src_clean, tgt_clean

    raise ConfigError(
        f"'{field_name}' must be a string or a dict with 'source' and 'target' keys."
    )


def _parse_column_mappings(raw_mappings: Any) -> ColumnMappings:
    """Parse column rename mappings.

    Supports either:
      - nested: {"source": {old: new}, "target": {old: new}}
      - flat shorthand (applied to target): {target_col: source_col}
    """
    if raw_mappings is None:
        return ColumnMappings()
    if not isinstance(raw_mappings, dict):
        raise ConfigError("'column_mappings' must be a mapping (YAML dict).")

    if "source" in raw_mappings or "target" in raw_mappings:
        src_map = raw_mappings.get("source") or {}
        tgt_map = raw_mappings.get("target") or {}
        if not isinstance(src_map, dict) or not isinstance(tgt_map, dict):
            raise ConfigError(
                "'column_mappings.source' and 'column_mappings.target' must be dicts."
            )
        return ColumnMappings(
            source={str(k).strip(): str(v).strip() for k, v in src_map.items()},
            target={str(k).strip(): str(v).strip() for k, v in tgt_map.items()},
        )

    # Flat dict maps target column names -> canonical/source names.
    return ColumnMappings(
        source={},
        target={str(k).strip(): str(v).strip() for k, v in raw_mappings.items()},
    )


def load_config(
    config_path: str | Path, tolerance_override: float | None = None
) -> ReconConfig:
    """Load and validate a reconciliation YAML configuration file."""
    path = Path(config_path)
    if not path.exists():
        raise ConfigError(f"Configuration file not found: {path}")
    if not path.is_file():
        raise ConfigError(f"Configuration path is not a file: {path}")

    try:
        content = path.read_text(encoding="utf-8")
        data = yaml.safe_load(content)
    except yaml.YAMLError as exc:
        raise ConfigError(f"Failed to parse YAML config '{path}': {exc}") from exc

    if not isinstance(data, dict):
        raise ConfigError(
            f"Configuration file '{path}' must contain a top-level YAML mapping."
        )

    keys = _parse_keys(data.get("keys"))

    amt_src, amt_tgt = _parse_side_columns(
        data.get("amount_column"), "amount_column", required=True
    )
    assert amt_src is not None and amt_tgt is not None

    date_src, date_tgt = _parse_side_columns(
        data.get("date_column"), "date_column", required=False
    )

    raw_tolerance = (
        tolerance_override
        if tolerance_override is not None
        else data.get("tolerance", 0.01)
    )
    try:
        tolerance = float(raw_tolerance)
    except (TypeError, ValueError) as exc:
        raise ConfigError(
            f"'tolerance' must be a non-negative number, got {raw_tolerance!r}."
        ) from exc
    if tolerance < 0:
        raise ConfigError(f"'tolerance' must be >= 0, got {tolerance}.")

    case_mode = str(data.get("case_mode", "upper")).strip().lower()
    if case_mode not in {"upper", "lower", "preserve"}:
        raise ConfigError(
            f"'case_mode' must be one of 'upper', 'lower', 'preserve'; got {case_mode!r}."
        )

    raw_chunk_size = data.get("chunk_size", 250_000)
    try:
        chunk_size = int(raw_chunk_size)
    except (TypeError, ValueError) as exc:
        raise ConfigError(
            f"'chunk_size' must be a positive integer, got {raw_chunk_size!r}."
        ) from exc
    if chunk_size <= 0:
        raise ConfigError(f"'chunk_size' must be > 0, got {chunk_size}.")

    raw_critical = data.get("critical_controls")
    if raw_critical is None:
        critical_controls = frozenset(DEFAULT_CRITICAL_CONTROLS)
    elif isinstance(raw_critical, list):
        critical_controls = frozenset(str(c).strip().upper() for c in raw_critical)
    else:
        raise ConfigError("'critical_controls' must be a list of control IDs (e.g. ['C1', 'C2']).")

    decimal_separator = str(data.get("decimal_separator", "."))
    thousands_separator = str(data.get("thousands_separator", ","))
    if len(decimal_separator) != 1 or len(thousands_separator) != 1:
        raise ConfigError(
            "'decimal_separator' and 'thousands_separator' must each be a single character."
        )
    if decimal_separator == thousands_separator:
        raise ConfigError(
            "'decimal_separator' and 'thousands_separator' must be distinct characters."
        )

    def _parse_pct(field_name: str) -> float | None:
        raw_val = data.get(field_name)
        if raw_val is None:
            return None
        try:
            pct = float(raw_val)
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"'{field_name}' must be a number between 0 and 100.") from exc
        if pct < 0 or pct > 100:
            raise ConfigError(f"'{field_name}' must be between 0 and 100, got {pct}.")
        return pct

    max_unmatched_pct = _parse_pct("max_unmatched_pct")
    max_mismatch_pct = _parse_pct("max_mismatch_pct")

    column_mappings = _parse_column_mappings(data.get("column_mappings"))

    return ReconConfig(
        keys=keys,
        amount_column=AmountColumns(source=amt_src, target=amt_tgt),
        date_column=DateColumns(source=date_src, target=date_tgt),
        tolerance=tolerance,
        column_mappings=column_mappings,
        case_mode=case_mode,
        chunk_size=chunk_size,
        decimal_separator=decimal_separator,
        thousands_separator=thousands_separator,
        max_unmatched_pct=max_unmatched_pct,
        max_mismatch_pct=max_mismatch_pct,
        critical_controls=critical_controls,
        raw=data,
    )
