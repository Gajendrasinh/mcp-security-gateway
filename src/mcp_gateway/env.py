"""Settings from the environment and from a ``.env`` file.

A config file can use ``${NAME}`` for a required value and ``${NAME:-default}`` for an optional one.
Values are read, never exported, so programs started by this tool do not inherit them.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Annotated, Any

from dotenv import dotenv_values
from pydantic import BeforeValidator

_REFERENCE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


class EnvError(Exception):
    """A setting is missing or the ``.env`` file cannot be read."""


def _split(value: Any) -> Any:
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    return value


# A list that may also be written as "one, two", because .env values are plain text.
CommaList = Annotated[list[str], BeforeValidator(_split)]


def read_settings(config_folder: Path | None = None) -> dict[str, str]:
    """Real environment variables win, then ``.env`` here, then ``.env`` beside the config."""
    settings: dict[str, str] = {}
    for folder in filter(None, (config_folder, Path.cwd())):
        path = folder / ".env"
        if not path.is_file():
            continue
        try:
            found = dotenv_values(path, interpolate=False, encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise EnvError(f"cannot read {path}: {type(exc).__name__}") from exc
        settings |= {k: v for k, v in found.items() if v}
    return settings | {k: v for k, v in os.environ.items() if v}


def expand(value: Any, settings: dict[str, str]) -> Any:
    """Fill in references. An empty setting counts as missing."""
    if isinstance(value, dict):
        return {k: expand(v, settings) for k, v in value.items()}
    if isinstance(value, list):
        return [expand(v, settings) for v in value]
    if not isinstance(value, str):
        return value

    def lookup(match: re.Match[str]) -> str:
        found = settings.get(match[1]) or match[2]
        if found is None:
            raise EnvError(f"environment variable {match[1]} is not set. Set it or add it to .env")
        return found

    return _REFERENCE.sub(lookup, value)
