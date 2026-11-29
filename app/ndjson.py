import json
from collections.abc import Iterable
from typing import Any


def parse_ndjson(text: str) -> list[dict[str, Any]]:
    """Parse newline-delimited JSON, ignoring blank lines but not malformed events."""
    events: list[dict[str, Any]] = []
    for line_number, line in enumerate(text.splitlines(), start=1):
        line = line.strip()
        if not line:
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid NDJSON on line {line_number}: {exc.msg}") from exc
        if not isinstance(value, dict):
            raise ValueError(f"NDJSON line {line_number} must contain a JSON object")
        events.append(value)
    return events


def parse_ndjson_lines(lines: Iterable[str]) -> list[dict[str, Any]]:
    """Parse an iterable of streamed lines (e.g. response.iter_lines())."""
    return parse_ndjson("\n".join(lines))
