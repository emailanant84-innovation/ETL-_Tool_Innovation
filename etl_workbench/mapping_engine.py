"""Deterministic CSV mapping shared by previews, fixture verification, and runs."""

import csv
from io import StringIO
from pathlib import Path

from etl_workbench.git_source import sha256
from etl_workbench.mapping_spec import FieldRule, MappingSnapshot

MAX_CSV_BYTES = 1_048_576


def parse_csv(content: bytes) -> tuple[list[str], list[list[str]]]:
    if not content or len(content) > MAX_CSV_BYTES:
        raise ValueError("Choose a nonempty CSV file of 1 MiB or less.")
    try:
        text = content.decode("utf-8-sig")
        if "\0" in text:
            raise ValueError("CSV files must contain UTF-8 text.")
        reader = csv.reader(StringIO(text, newline=""), strict=True)
        columns = next((row for row in reader if row), [])
        if (
            not columns
            or any(not column.strip() for column in columns)
            or len(columns) != len(set(columns))
        ):
            raise ValueError("The CSV header must contain distinct, nonempty column names.")
        rows = [row for row in reader if row]
    except (UnicodeError, csv.Error) as exc:
        raise ValueError("The input must be a well-formed UTF-8 CSV file.") from exc
    if any(len(row) != len(columns) for row in rows):
        raise ValueError("Every CSV record must have the same number of fields as the header.")
    return columns, rows


def evaluator_sha256() -> str:
    return sha256(Path(__file__).read_bytes())


def map_value(value: str, rule: FieldRule, lookup: dict[str, str], row_number: int) -> str:
    match rule.operation:
        case "trim":
            return value.strip()
        case "uppercase":
            return value.upper()
        case "lowercase":
            return value.lower()
        case "lookup":
            if value in lookup:
                return lookup[value]
            match rule.on_unmapped:
                case "keep":
                    return value
                case "blank":
                    return ""
                case "error":
                    raise ValueError(
                        f"No lookup match for '{rule.target}' in data row {row_number}."
                    )
        case "copy":
            return value


def prepare_input(content: bytes, mapping: MappingSnapshot | None) -> bytes:
    if mapping is None:
        return content
    if mapping.evaluator_sha256 != evaluator_sha256():
        raise ValueError("Use the mapping evaluator version recorded by this mapping.")
    columns, rows = parse_csv(content)
    positions = {column: index for index, column in enumerate(columns)}
    missing = [field.source for field in mapping.fields if field.source not in positions]
    if missing:
        raise ValueError("Missing mapping source fields: " + ", ".join(dict.fromkeys(missing)))

    lookups = {
        reference.id: {entry.source: entry.target for entry in reference.entries}
        for reference in mapping.references
    }
    rules = [
        (field, positions[field.source], lookups[field.reference_id] if field.reference_id else {})
        for field in mapping.fields
    ]
    output = bytearray()
    line = StringIO(newline="")
    writer = csv.writer(line)

    def append(record: list[str]) -> None:
        writer.writerow(record)
        line.seek(0)
        output.extend(line.read().encode())
        line.seek(0)
        line.truncate()
        if len(output) > MAX_CSV_BYTES:
            raise ValueError("Mapped CSV exceeds the 1 MiB development batch limit.")

    append([field.target for field in mapping.fields])
    for row_number, row in enumerate(rows, start=1):
        append([map_value(row[index], rule, lookup, row_number) for rule, index, lookup in rules])
    return bytes(output)
