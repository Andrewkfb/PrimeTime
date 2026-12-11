"""Port of `Database/SQLite.swift`: one SQLite connection shared by every thread."""
from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any, TypeVar

T = TypeVar("T")

#: Values that can be bound: Swift `SQLBindable` (Int, Int64, Double, String, Bool and their optionals).
SQLValue = int | float | str | None


class SQLiteError(Exception):
    """Swift `SQLiteError`: the SQLite result code and message."""

    def __init__(self, code: int, message: str):
        super().__init__(code, message)
        self.code = code
        self.message = message

    def __str__(self) -> str:
        return f"SQLite error {self.code}: {self.message}"

    @classmethod
    def wrap(cls, error: sqlite3.Error) -> SQLiteError:
        code = getattr(error, "sqlite_errorcode", None)
        return cls(code if isinstance(code, int) else 1, str(error))


class Database:
    """One SQLite connection. All access is serialized by a reentrant lock, so a `Database` can be shared between
    threads; use `transaction` to group statements atomically.

    Opens with a 5 second busy timeout, `PRAGMA foreign_keys = ON` and, except for `:memory:`, WAL journaling.
    The connection is in autocommit mode: statements outside `transaction` commit on their own, and `execute`
    (which may hold several statements) never commits implicitly.
    """

    def __init__(self, path: str):
        try:
            self._connection = sqlite3.connect(path, autocommit=True, check_same_thread=False, timeout=5.0)
        except sqlite3.Error as error:
            raise SQLiteError.wrap(error) from None
        self._lock = threading.RLock()
        self.path = path
        #: Swift `cachedRuleIndex`: the rule engine's cached index, cleared whenever the database changes.
        self.cached_rule_index: Any = None
        self.execute("PRAGMA foreign_keys = ON")
        if path != ":memory:":
            self.execute("PRAGMA journal_mode = WAL")

    def close(self) -> None:
        """Closes the connection (Swift does this in `deinit`)."""
        with self._lock:
            self._connection.close()

    def __del__(self) -> None:
        # Swift closes the connection in `deinit`.
        connection = getattr(self, "_connection", None)
        if connection is not None:
            try:
                connection.close()
            except Exception:  # noqa: BLE001
                pass

    def __enter__(self) -> Database:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def execute(self, sql: str) -> None:
        """Runs one or more statements (`sqlite3_exec`). Always clears `cached_rule_index`."""
        with self._lock:
            try:
                self._connection.executescript(sql)
            except sqlite3.Error as error:
                raise SQLiteError.wrap(error) from None
            finally:
                self.cached_rule_index = None

    def run(self, sql: str, *values: SQLValue) -> int:
        """Runs a statement that returns no rows; returns `sqlite3_changes()` and clears `cached_rule_index`
        when it changed anything."""
        with self._lock:
            try:
                cursor = self._connection.execute(sql, values)
                changed = cursor.rowcount
                cursor.close()
                if changed < 0:
                    changed = self._connection.execute("SELECT changes()").fetchone()[0]
            except sqlite3.Error as error:
                raise SQLiteError.wrap(error) from None
            if changed > 0:
                self.cached_rule_index = None
            return changed

    def query(self, sql: str, *values: SQLValue) -> list[Row]:
        """Runs a statement and returns every row, copied out (Swift `query`)."""
        with self._lock:
            try:
                cursor = self._connection.execute(sql, values)
                rows = cursor.fetchall()
                names = [column[0] for column in cursor.description] if cursor.description else []
                cursor.close()
            except sqlite3.Error as error:
                raise SQLiteError.wrap(error) from None
        return [Row._from_tuple(names, row) for row in rows]

    def for_each_row(self, body: Callable[[Row], None], sql: str, *values: SQLValue) -> None:
        """Calls `body` with each row as it is read, holding the lock throughout, so a large result is never held all
        at once (`query` copies every row out first)."""
        with self._lock:
            try:
                cursor = self._connection.execute(sql, values)
                names = [column[0] for column in cursor.description] if cursor.description else []
            except sqlite3.Error as error:
                raise SQLiteError.wrap(error) from None
            try:
                while True:
                    try:
                        batch = cursor.fetchmany(256)
                    except sqlite3.Error as error:
                        raise SQLiteError.wrap(error) from None
                    if not batch:
                        break
                    for values_tuple in batch:
                        body(Row._from_tuple(names, values_tuple))
            finally:
                cursor.close()

    def query_values(self, sql: str, *values: SQLValue) -> list[tuple[Any, ...]]:
        """`query` without the `Row` wrapper, for hot paths: each row is a tuple in column order. Unlike `Row`,
        BLOB columns come back as bytes; callers apply the `Row` accessor rules themselves."""
        with self._lock:
            try:
                cursor = self._connection.execute(sql, values)
                rows = cursor.fetchall()
                cursor.close()
            except sqlite3.Error as error:
                raise SQLiteError.wrap(error) from None
        return rows

    def insert(self, sql: str, *values: SQLValue) -> int:
        """Runs an INSERT and returns its row ID under one lock acquisition."""
        with self._lock:
            self.run(sql, *values)
            return self.last_insert_row_id

    @property
    def last_insert_row_id(self) -> int:
        with self._lock:
            return self._connection.execute("SELECT last_insert_rowid()").fetchone()[0]

    def transaction(self, body: Callable[[], T]) -> T:
        """Runs `body` in a `BEGIN IMMEDIATE` transaction, rolling back (and re-raising) if it raises."""
        with self._lock:
            self.execute("BEGIN IMMEDIATE")
            try:
                result = body()
                self.execute("COMMIT")
                return result
            except BaseException:
                try:
                    self.execute("ROLLBACK")
                except SQLiteError:
                    pass
                raise

    def with_lock(self, body: Callable[[], T]) -> T:
        """Runs `body` holding the connection lock (Swift `withLock`)."""
        with self._lock:
            return body()

    @contextmanager
    def locked(self) -> Iterator[Database]:
        """`with db.locked():` — the context-manager form of `with_lock`."""
        with self._lock:
            yield self

    def snapshot(self, path: str) -> None:
        """Writes a standalone copy with SQLite's backup API, which includes committed WAL pages."""
        with self._lock:
            try:
                target = sqlite3.connect(path)
            except sqlite3.Error as error:
                raise SQLiteError.wrap(error) from None
            try:
                self._connection.backup(target)
            except sqlite3.Error as error:
                raise SQLiteError.wrap(error) from None
            finally:
                target.close()

    @property
    def schema_version(self) -> int:
        """The highest applied migration, 0 for a new database or when it cannot be read."""
        try:
            row = self.query("SELECT MAX(version) AS version FROM schema_migrations")
        except SQLiteError:
            return 0
        return (row[0].int("version") if row else None) or 0

    def migrate(self, migrations: list[str] | None = None) -> None:
        """Creates a new database or checks an existing one; see `primetime.database.migrations.migrate`."""
        from primetime.database.migrations import migrate
        migrate(self) if migrations is None else migrate(self, migrations)


class Row:
    """A result row copied out of the statement (Swift `Row`). Columns are looked up by name; the typed
    accessors return None for NULL or a value of another storage class, as in Swift. BLOBs read as NULL."""

    __slots__ = ("_values",)

    def __init__(self, values: dict[str, SQLValue] | None = None):
        self._values: dict[str, SQLValue] = values or {}

    @classmethod
    def _from_tuple(cls, names: list[str], values: tuple[Any, ...]) -> Row:
        row = cls.__new__(cls)
        mapping = dict(zip(names, values))
        for name, value in mapping.items():
            if isinstance(value, (bytes, bytearray, memoryview)):
                mapping[name] = None
        row._values = mapping
        return row

    def __getitem__(self, column: str) -> SQLValue:
        """The raw value (Swift `row[column]`): int, float, str or None (also for a missing column)."""
        return self._values.get(column)

    def __contains__(self, column: object) -> bool:
        return column in self._values

    def keys(self) -> list[str]:
        return list(self._values)

    def as_dict(self) -> dict[str, SQLValue]:
        return dict(self._values)

    def merging(self, extra: dict[str, SQLValue]) -> Row:
        """A copy with extra or replaced columns."""
        return Row({**self._values, **extra})

    def int(self, column: str) -> int | None:
        """INTEGER as is, REAL truncated toward zero, otherwise None."""
        value = self._values.get(column)
        kind = type(value)
        if kind is int:
            return value  # type: ignore[return-value]
        if kind is float:
            return int(value)  # type: ignore[arg-type]
        return None

    def int64(self, column: str) -> int | None:
        return self.int(column)

    def double(self, column: str) -> float | None:
        """INTEGER or REAL as a float, otherwise None."""
        value = self._values.get(column)
        kind = type(value)
        if kind is float:
            return value  # type: ignore[return-value]
        if kind is int:
            return float(value)  # type: ignore[arg-type]
        return None

    def string(self, column: str) -> str | None:
        """TEXT only; numbers are not converted."""
        value = self._values.get(column)
        return value if type(value) is str else None

    def bool(self, column: str) -> bool | None:
        """`int(column) != 0`, or None."""
        value = self.int(column)
        return None if value is None else value != 0

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Row) and self._values == other._values

    def __repr__(self) -> str:  # Column names only: rows may hold private library data.
        return f"Row({list(self._values)!r})"
