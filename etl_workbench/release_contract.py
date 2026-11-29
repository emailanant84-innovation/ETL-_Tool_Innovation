import json
from dataclasses import dataclass
from pathlib import Path

from etl_workbench.git_source import sha256

HARNESS = Path(__file__).with_name("spark_harness.py")
MAX_ROWS = 10_000
RESULT_PREFIX = b"WORKBENCH_RESULT "


@dataclass(frozen=True)
class RowFingerprint:
    count: int
    sha256: str


def canonical_json(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def fingerprint_rows(rows: object) -> RowFingerprint:
    if not isinstance(rows, list) or len(rows) > MAX_ROWS:
        raise ValueError(f"Verification supports up to {MAX_ROWS:,} output rows.")
    if any(not isinstance(row, dict) for row in rows):
        raise ValueError("Each output row must be a JSON object.")
    canonical = b"".join(row + b"\n" for row in sorted(canonical_json(row) for row in rows))
    return RowFingerprint(len(rows), sha256(canonical))


def fingerprint_fixture(data: bytes) -> RowFingerprint:
    try:
        return fingerprint_rows([json.loads(line) for line in data.decode().splitlines() if line])
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("The expected fixture must contain UTF-8 JSON lines.") from exc
