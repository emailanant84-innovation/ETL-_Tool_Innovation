"""Bounded SQL previews over one materialized snapshot."""

import math
import sqlite3
import time
from collections.abc import Iterable, Sequence
from contextlib import closing
from dataclasses import dataclass

from etl_workbench.release_contract import canonical_json

MAX_SQL_BYTES = 8192
MAX_COLUMNS = 256
MAX_CELLS = 1_000_000
MAX_RESULT_ROWS = 100
MAX_RESULT_BYTES = 256 * 1024
MAX_STEPS = 1_000_000
STEP_INTERVAL = 256
FUNCTIONS = frozenset(
    [
        "abs",
        "avg",
        "cast",
        "coalesce",
        "count",
        "glob",
        "group_concat",
        "ifnull",
        "instr",
        "json_extract",
        "json_type",
        "json_valid",
        "length",
        "like",
        "lower",
        "ltrim",
        "max",
        "min",
        "nullif",
        "replace",
        "round",
        "rtrim",
        "substr",
        "substring",
        "sum",
        "total",
        "trim",
        "typeof",
        "upper",
    ]
)

type Cell = str | int | float | None


class QueryError(ValueError):
    pass


@dataclass(frozen=True)
class Column:
    source: str
    sql_name: str


@dataclass(frozen=True)
class Result:
    columns: list[str]
    rows: list[list[Cell]]
    truncated: bool


def validate_sql(sql: str) -> str:
    try:
        if "\0" in sql or len(sql.encode()) > MAX_SQL_BYTES:
            raise QueryError("Enter a SQL statement of up to 8 KiB.")
    except UnicodeError as exc:
        raise QueryError("Enter SQL as UTF-8 text.") from exc
    return sql


def query_columns(names: list[str], rows: int) -> list[Column]:
    if len(names) > MAX_COLUMNS or len(names) * rows > MAX_CELLS:
        raise QueryError("This snapshot exceeds the SQL preview size limit.")
    used = set()
    reserved = {name.lower() for name in names}
    columns = []
    for i, name in enumerate(names, start=1):
        alias = name
        if not name or "\0" in name or name.lower() in used:
            alias = f"column_{i}"
            while alias in reserved:
                alias += "_"
        used.add(alias.lower())
        columns.append(Column(name, alias))
    return columns


def identifier(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def input_cell(value: object) -> Cell:
    if value is None or isinstance(value, (str, float)):
        return value
    if isinstance(value, int):
        return value if -(2**63) <= value < 2**63 else str(value)
    return canonical_json(value).decode()


def output_cell(value: Cell | bytes) -> Cell:
    if isinstance(value, bytes):
        return "0x" + value.hex()
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, int) and abs(value) >= 2**53:
        return str(value)
    return value


def authorize(
    action: int,
    arg1: str | None,
    arg2: str | None,
    database: str | None,
    _source: str | None,
) -> int:
    if action == sqlite3.SQLITE_SELECT:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_READ and arg1 == "snapshot" and database in (None, "main"):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_FUNCTION and arg2 in FUNCTIONS:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def execute(sql: str, columns: list[Column], rows: Iterable[Sequence[object]]) -> Result:
    validate_sql(sql)
    remaining = MAX_STEPS

    def stop() -> bool:
        nonlocal remaining
        remaining -= STEP_INTERVAL
        return remaining <= 0 or time.monotonic() >= deadline

    try:
        with closing(sqlite3.connect(":memory:", autocommit=True)) as connection:
            connection.execute("PRAGMA temp_store=MEMORY")
            names = ", ".join(identifier(column.sql_name) for column in columns) or '"_empty"'
            connection.execute(f"CREATE TABLE snapshot ({names})")
            if columns:
                placeholders = ", ".join("?" for _ in columns)
                connection.executemany(
                    f"INSERT INTO snapshot VALUES ({placeholders})",
                    (tuple(input_cell(value) for value in row) for row in rows),
                )
            connection.execute("PRAGMA query_only=ON")
            for limit, value in (
                (sqlite3.SQLITE_LIMIT_LENGTH, MAX_RESULT_BYTES),
                (sqlite3.SQLITE_LIMIT_SQL_LENGTH, MAX_SQL_BYTES + 1),
                (sqlite3.SQLITE_LIMIT_COLUMN, MAX_COLUMNS),
                (sqlite3.SQLITE_LIMIT_EXPR_DEPTH, 50),
                (sqlite3.SQLITE_LIMIT_COMPOUND_SELECT, 12),
                (sqlite3.SQLITE_LIMIT_VDBE_OP, 50_000),
            ):
                connection.setlimit(limit, value)
            connection.set_authorizer(authorize)
            deadline = time.monotonic() + 1
            connection.set_progress_handler(stop, STEP_INTERVAL)
            cursor = connection.execute(sql)
            if cursor.description is None:
                raise QueryError("Enter one read-only SQL statement.")
            headings = [item[0] for item in cursor.description]
            remaining_bytes = MAX_RESULT_BYTES - len(canonical_json(headings))
            if remaining_bytes <= 0:
                raise QueryError("The result column names exceed the preview limit.")
            result = []
            for row in cursor:
                if len(result) == MAX_RESULT_ROWS:
                    return Result(headings, result, True)
                cells = [output_cell(cell) for cell in row]
                remaining_bytes -= len(canonical_json(cells)) + 1
                if remaining_bytes < 0:
                    return Result(headings, result, True)
                result.append(cells)
            return Result(headings, result, False)
    except MemoryError as exc:
        raise QueryError("The SQL statement exceeded the preview complexity limit.") from exc
    except UnicodeError as exc:
        raise QueryError("The snapshot and query must contain valid UTF-8 text.") from exc
    except sqlite3.Error as exc:
        code = getattr(exc, "sqlite_errorcode", None)
        if code == sqlite3.SQLITE_INTERRUPT:
            raise QueryError("The query exceeded the execution budget. Reduce its scope.") from exc
        if code in (sqlite3.SQLITE_AUTH, sqlite3.SQLITE_READONLY):
            raise QueryError("Use a read-only SQL query on the snapshot table.") from exc
        raise QueryError(str(exc)[:200]) from exc
