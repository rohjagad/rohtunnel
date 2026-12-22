"""Shared validation helpers for form/service input."""

from __future__ import annotations

from typing import Any


class ValidationError(ValueError):
    """Field errors suitable for rendering back into a form."""

    def __init__(self, errors: dict[str, str]):
        super().__init__("; ".join(f"{key}: {value}" for key, value in errors.items()))
        self.errors = dict(errors)


def parse_int(
    value: Any,
    *,
    field: str,
    minimum: int | None = None,
    maximum: int | None = None,
    required: bool = True,
    default: int | None = None,
) -> int | None:
    """Parse a strict base-10 integer from form/JSON input."""
    if value is None or (isinstance(value, str) and value.strip() == ""):
        if not required:
            return default
        raise ValueError(f"{field} is required")
    if isinstance(value, bool):
        raise ValueError(f"{field} must be a whole number")
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, str):
        raw = value.strip()
        if not raw.isdigit() and not (raw.startswith("-") and raw[1:].isdigit()):
            raise ValueError(f"{field} must be a whole number")
        parsed = int(raw)
    else:
        raise ValueError(f"{field} must be a whole number")
    if minimum is not None and parsed < minimum:
        raise ValueError(f"{field} must be at least {minimum}")
    if maximum is not None and parsed > maximum:
        raise ValueError(f"{field} must be at most {maximum}")
    return parsed


def parse_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() in {"1", "true", "yes", "on"}
