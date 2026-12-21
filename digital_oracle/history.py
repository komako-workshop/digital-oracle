"""Read-only access to a SQLite price-history store.

A collector that runs the snapshots on a schedule leaves a database behind
(``/var/lib/oracle-history/prices.sqlite`` on the hosted service) with three
tables:

* ``runs``              one row per collection run,
* ``series_points``     one row per metric per run: the value of a signal card,
* ``prediction_books``  one row per prediction market per run: its odds and book.

This module answers four questions about such a file — what is in it, which
metrics it tracks, how one metric moved, how one market's book moved — and
never writes to it: the connection is opened ``mode=ro`` with
``PRAGMA query_only``.

The reader does not assume exact column names. It looks the tables up, reads
their columns, and picks the id / time / value columns from a list of likely
names (``metric_id``, ``ts``, ``value`` …), so a collector whose schema
differs slightly, or grows a column later, keeps working. A table that keeps
no time of its own but points at a run (``run_id``) is dated through ``runs``.
The time a row was collected (``ts_utc``) always wins over the date its source
stamped on the reading (``as_of``): the latter is empty for derived metrics
and comes in whatever precision each source publishes.
When a table or a column it needs is missing it says which, instead of
guessing.
"""

from __future__ import annotations

import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Sequence

__all__ = ["HistoryError", "HistoryStore"]

RUNS_TABLE = "runs"
SERIES_TABLE = "series_points"
BOOKS_TABLE = "prediction_books"

#: Likely column names, most specific first.
_METRIC_COLUMNS = ("metric_id", "metric", "series_id", "card_id", "signal_id", "series", "name", "key")
_MARKET_COLUMNS = ("market_id", "market", "ticker", "market_ticker", "slug", "condition_id", "token_id", "contract_id")
_TIME_COLUMNS = ("ts", "ts_utc", "observed_at", "captured_at", "collected_at", "fetched_at", "recorded_at",
                 "run_at", "started_at", "created_at", "timestamp", "time", "as_of", "date")
_VALUE_COLUMNS = ("value", "latest", "val", "price", "close", "reading")
_TITLE_COLUMNS = ("title", "question", "name", "label", "description")
_LABEL_COLUMNS = ("label", "title", "description")
_CATEGORY_COLUMNS = ("category", "topic", "group")
_ODDS_COLUMNS = ("yes_prob", "probability", "prob", "yes_price", "mid", "price")
_VENUE_COLUMNS = ("venue", "source", "provider", "exchange")
_UNIT_COLUMNS = ("unit", "units")
_RUN_LINK_COLUMNS = ("run_id", "run")
_RUN_KEY_COLUMNS = ("id", "run_id")

MAX_POINTS = 2000

#: Wall-clock budget of one connection's queries; a scan over it is interrupted.
QUERY_SECONDS = 15.0
MAX_CELL_CHARS = 600


class HistoryError(RuntimeError):
    """The store cannot answer; ``hint`` says what the caller can do instead."""

    def __init__(self, message: str, *, hint: str = "") -> None:
        super().__init__(message)
        self.hint = hint


def _pick(columns: Sequence[str], candidates: Sequence[str]) -> str | None:
    lowered = {column.lower(): column for column in columns}
    for candidate in candidates:
        if candidate in lowered:
            return lowered[candidate]
    return None


def _quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _cell(value: Any) -> Any:
    if isinstance(value, bytes):
        return f"<{len(value)} bytes>"
    if isinstance(value, str) and len(value) > MAX_CELL_CHARS:
        return value[: MAX_CELL_CHARS - 1] + "…"
    if isinstance(value, float):
        return float(f"{value:.7g}")
    return value


def _thin(rows: list[Any], limit: int) -> list[Any]:
    """At most ``limit`` rows, evenly spaced, always keeping the first and the last."""
    if limit <= 0 or len(rows) <= limit:
        return rows
    if limit == 1:
        return rows[-1:]
    step = (len(rows) - 1) / (limit - 1)
    return [rows[round(index * step)] for index in range(limit)]


class HistoryStore:
    """A read-only view of the history database at ``path``."""

    def __init__(self, path: str | Path, *, query_seconds: float = QUERY_SECONDS) -> None:
        self.path = Path(path)
        self.query_seconds = float(query_seconds)

    @property
    def available(self) -> bool:
        return self.path.is_file()

    # ── plumbing ─────────────────────────────────────────────────

    def _connect(self) -> sqlite3.Connection:
        if not self.available:
            raise HistoryError(
                "the history database is not present on this server",
                hint="use oracle_snapshot or oracle_signal for live readings",
            )
        try:
            connection = sqlite3.connect(f"{self.path.resolve().as_uri()}?mode=ro", uri=True, timeout=5.0)
            connection.execute("PRAGMA query_only = ON")
        except sqlite3.Error as exc:
            raise HistoryError(f"cannot open the history database: {exc}") from exc
        # A store that has grown large must not pin a worker: SQLite calls this
        # every few thousand steps and aborts the statement once it returns true.
        deadline = time.monotonic() + self.query_seconds
        connection.set_progress_handler(lambda: time.monotonic() > deadline, 20_000)
        return connection

    @staticmethod
    def _tables(connection: sqlite3.Connection) -> dict[str, list[str]]:
        tables: dict[str, list[str]] = {}
        rows = connection.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
        for (name,) in rows:
            columns = connection.execute(f"PRAGMA table_info({_quote(name)})").fetchall()
            tables[name] = [column[1] for column in columns]
        return tables

    @staticmethod
    def _shape(tables: dict[str, list[str]], table: str) -> tuple[list[str], str, str | None]:
        """``(columns, FROM clause, time expression)`` for ``table``, aliased ``p``.

        The time is the table's own time column when it has one, otherwise the
        time of the run each row belongs to.
        """
        if table not in tables:
            raise HistoryError(
                f"the history database has no table {table!r}",
                hint="tables present: " + (", ".join(tables) or "(none)"),
            )
        columns = tables[table]
        source = f"{_quote(table)} AS p"
        own = _pick(columns, _TIME_COLUMNS)
        if own:
            return columns, source, f"p.{_quote(own)}"
        link = _pick(columns, _RUN_LINK_COLUMNS)
        run_columns = tables.get(RUNS_TABLE, [])
        run_key, run_time = _pick(run_columns, _RUN_KEY_COLUMNS), _pick(run_columns, _TIME_COLUMNS)
        if table != RUNS_TABLE and link and run_key and run_time:
            source += f" JOIN {_quote(RUNS_TABLE)} AS r ON p.{_quote(link)} = r.{_quote(run_key)}"
            return columns, source, f"r.{_quote(run_time)}"
        return columns, source, None

    @staticmethod
    def _time_floor(connection: sqlite3.Connection, source: str, time_sql: str, days: float) -> Any:
        """The cutoff for "the last ``days`` days", in the unit the column actually stores."""
        newest = connection.execute(f"SELECT MAX({time_sql}) FROM {source}").fetchone()[0]
        if newest is None:
            return None
        cutoff = datetime.now(timezone.utc) - timedelta(days=days)
        if isinstance(newest, (int, float)):
            seconds = cutoff.timestamp()
            return seconds * 1000.0 if newest > 1e11 else seconds  # epoch milliseconds or seconds
        text = str(newest)
        if len(text) <= 10:
            return cutoff.date().isoformat()
        if "T" in text:
            return cutoff.strftime("%Y-%m-%dT%H:%M:%S")
        return cutoff.strftime("%Y-%m-%d %H:%M:%S")

    # ── the four questions ───────────────────────────────────────

    def age_seconds(self) -> int | None:
        """How long ago the store was last written to; ``None`` if that cannot be read."""
        newest = None
        for path in (self.path, self.path.with_name(self.path.name + "-wal")):
            try:
                info = path.stat()
            except OSError:
                continue
            # A reader can create an empty WAL file: only one with content is a write.
            if info.st_size and (newest is None or info.st_mtime > newest):
                newest = info.st_mtime
        return None if newest is None else max(0, int(time.time() - newest))

    def status(self) -> dict[str, Any]:
        """Tables, columns, row counts and the time span each table covers."""
        connection = self._connect()
        try:
            tables = self._tables(connection)
            described: dict[str, Any] = {}
            for name, columns in tables.items():
                row: dict[str, Any] = {"columns": columns}
                try:
                    row["rows"] = connection.execute(f"SELECT COUNT(*) FROM {_quote(name)}").fetchone()[0]
                    _, source, time_sql = self._shape(tables, name)
                    if time_sql and row["rows"]:
                        first, last = connection.execute(
                            f"SELECT MIN({time_sql}), MAX({time_sql}) FROM {source}"
                        ).fetchone()
                        row["first"], row["last"] = _cell(first), _cell(last)
                except sqlite3.Error as exc:
                    row["error"] = str(exc)
                described[name] = row
        finally:
            connection.close()
        missing = [name for name in (RUNS_TABLE, SERIES_TABLE, BOOKS_TABLE) if name not in described]
        series = described.get(SERIES_TABLE, {})
        summary = (
            f"History store: {len(described)} tables; {SERIES_TABLE} {series.get('rows', 0)} rows"
            + (f" from {series.get('first')} to {series.get('last')}" if series.get("first") is not None else "")
            + (f"; missing: {', '.join(missing)}" if missing else "")
        )
        return {"summary_line": summary, "tables": described, "missing_tables": missing}

    def metrics(self, *, limit: int = 200, contains: str | None = None) -> dict[str, Any]:
        """Every metric the store tracks, with its point count, span and newest value."""
        connection = self._connect()
        try:
            columns, source, time_sql = self._shape(self._tables(connection), SERIES_TABLE)
            metric = _pick(columns, _METRIC_COLUMNS)
            if metric is None:
                raise HistoryError(
                    f"{SERIES_TABLE} has no metric id column", hint="columns: " + ", ".join(columns)
                )
            # What each metric is, read off its newest row: the value, then the words that describe it.
            newest_columns = [(name, column) for name, column in (
                ("latest", _pick(columns, _VALUE_COLUMNS)), ("unit", _pick(columns, _UNIT_COLUMNS)),
                ("label", _pick(columns, _LABEL_COLUMNS)), ("category", _pick(columns, _CATEGORY_COLUMNS)),
                ("source", _pick(columns, _VENUE_COLUMNS)),
            ) if column and column != metric]
            select = [f"p.{_quote(metric)}", "COUNT(*)"]
            names = ["metric_id", "points"]
            if time_sql:
                select += [f"MIN({time_sql})", f"MAX({time_sql})"]
                names += ["first", "last"]
            where, arguments = "", []
            if contains:
                # The filter reads the id and its description, so "gold" finds AU9999 filed under china_gold.
                searched = [metric] + [column for name, column in newest_columns if name in ("label", "category", "source")]
                where = " WHERE " + " OR ".join(f"p.{_quote(column)} LIKE ? ESCAPE '\\'" for column in searched)
                escaped = contains.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                arguments += [f"%{escaped}%"] * len(searched)
            rows = connection.execute(
                f"SELECT {', '.join(select)} FROM {source}{where} "
                f"GROUP BY p.{_quote(metric)} ORDER BY p.{_quote(metric)} LIMIT ?",
                [*arguments, max(1, limit)],
            ).fetchall()
            listed: list[dict[str, Any]] = []
            for row in rows:
                item = {name: _cell(cell) for name, cell in zip(names, row)}
                if newest_columns and newest_columns[0][0] == "latest" and time_sql:
                    newest = connection.execute(
                        f"SELECT {', '.join('p.' + _quote(column) for _, column in newest_columns)} "
                        f"FROM {source} WHERE p.{_quote(metric)} = ? ORDER BY {time_sql} DESC LIMIT 1",
                        (row[0],),
                    ).fetchone()
                    for (name, _), cell in zip(newest_columns, newest or ()):
                        if name == "latest" or cell not in (None, ""):
                            item[name] = _cell(cell)
                listed.append(item)
        finally:
            connection.close()
        return {
            "summary_line": f"History store: {len(listed)} metrics"
                            + (f" matching {contains!r}" if contains else "")
                            + (f" (first {limit} shown)" if len(listed) >= limit else ""),
            "metrics": listed,
        }

    def series(self, metric_id: str, *, days: float = 30, limit: int = 200) -> dict[str, Any]:
        """One metric's points over the last ``days`` days, oldest first, as ``[time, value]`` pairs."""
        if not metric_id:
            raise HistoryError("metric_id is required", hint='list them with action="metrics"')
        connection = self._connect()
        try:
            columns, source, time_sql = self._shape(self._tables(connection), SERIES_TABLE)
            metric, value = _pick(columns, _METRIC_COLUMNS), _pick(columns, _VALUE_COLUMNS)
            if not (metric and time_sql and value):
                raise HistoryError(
                    f"{SERIES_TABLE} lacks a metric, time or value column", hint="columns: " + ", ".join(columns)
                )
            unit = _pick(columns, _UNIT_COLUMNS)
            label = _pick([column for column in columns if column != metric], _LABEL_COLUMNS)
            floor = self._time_floor(connection, source, time_sql, days)
            where, arguments = f"p.{_quote(metric)} = ?", [metric_id]
            if floor is not None:
                where += f" AND {time_sql} >= ?"
                arguments.append(floor)
            # Always four columns, so the positions below hold whatever the table has.
            rows = connection.execute(
                f"SELECT {time_sql}, p.{_quote(value)}, "
                + (f"p.{_quote(unit)}" if unit else "NULL") + ", "
                + (f"p.{_quote(label)}" if label else "NULL")
                + f" FROM {source} WHERE {where} ORDER BY {time_sql} DESC LIMIT ?",
                [*arguments, MAX_POINTS + 1],
            ).fetchall()
            known = bool(rows) or connection.execute(
                f"SELECT 1 FROM {_quote(SERIES_TABLE)} WHERE {_quote(metric)} = ? LIMIT 1", (metric_id,)
            ).fetchone() is not None
        finally:
            connection.close()
        if not known:
            raise HistoryError(f"no metric {metric_id!r} in the history store", hint='list them with action="metrics"')
        # Read newest first so a window over the cap keeps its latest points, then restore time order.
        capped = len(rows) > MAX_POINTS
        rows = rows[:MAX_POINTS][::-1]
        points = [[_cell(row[0]), _cell(row[1])] for row in rows]
        shown = _thin(points, max(2, limit))
        result: dict[str, Any] = {
            "metric_id": metric_id,
            "days": days,
            "points_total": len(points),
            "points": shown,
        }
        unit_text = next((row[2] for row in reversed(rows) if row[2]), "")
        if unit_text:
            result["unit"] = unit_text
        label_text = next((row[3] for row in reversed(rows) if row[3]), "")
        if label_text:
            result["label"] = _cell(label_text)
        numbers = [point[1] for point in points if isinstance(point[1], (int, float))]
        if numbers:
            result.update(first=numbers[0], last=numbers[-1], low=min(numbers), high=max(numbers))
            result["change"] = float(f"{numbers[-1] - numbers[0]:.7g}")
        if len(shown) < len(points):
            result["note"] = f"{len(shown)} of {len(points)} points shown, evenly spaced; raise limit for more"
        if capped:
            result["note"] = (
                f"more than {MAX_POINTS} points in the window: the newest {MAX_POINTS} were read; narrow days"
            )
        if points:
            span = f"{points[0][0]} to {points[-1][0]}"
            move = (
                f"{numbers[0]} to {numbers[-1]} ({result['change']:+g}{' ' + unit_text if unit_text else ''}), "
                f"low {min(numbers)}, high {max(numbers)}" if numbers else "non-numeric values"
            )
            result["summary_line"] = f"{metric_id}: {len(points)} points over {days:g}d ({span}); {move}"
        else:
            result["summary_line"] = f"{metric_id}: no points in the last {days:g} days"
        return result

    def books(self, market_id: str | None = None, *, days: float = 7, limit: int = 50) -> dict[str, Any]:
        """Prediction-market rows. Without ``market_id``: the markets tracked. With it: that market over time."""
        connection = self._connect()
        try:
            columns, source, time_sql = self._shape(self._tables(connection), BOOKS_TABLE)
            market = _pick(columns, _MARKET_COLUMNS)
            if market is None:
                raise HistoryError(
                    f"{BOOKS_TABLE} has no market id column", hint="columns: " + ", ".join(columns)
                )
            if not market_id:
                extras = [column for column in (_pick(columns, _VENUE_COLUMNS), _pick(columns, _TITLE_COLUMNS))
                          if column and column != market]
                if time_sql:
                    # With one MAX() in the query SQLite reads the bare columns off the row that holds
                    # it: each market is described, and priced, by its newest row.
                    odds = _pick(columns, _ODDS_COLUMNS)
                    extras += [odds] if odds and odds not in (market, *extras) else []
                    select = [f"p.{_quote(market)}", "COUNT(*)"] + [f"p.{_quote(column)}" for column in extras]
                    select.append(f"MAX({time_sql})")
                    names = ["market_id", "rows", *extras, "last"]
                else:
                    select = [f"p.{_quote(market)}", "COUNT(*)"] + [f"MAX(p.{_quote(column)})" for column in extras]
                    names = ["market_id", "rows", *extras]
                rows = connection.execute(
                    f"SELECT {', '.join(select)} FROM {source} GROUP BY p.{_quote(market)} "
                    f"ORDER BY COUNT(*) DESC, p.{_quote(market)} LIMIT ?",
                    (max(1, limit),),
                ).fetchall()
                listed = [{name: _cell(cell) for name, cell in zip(names, row)} for row in rows]
                return {
                    "summary_line": f"History store: {len(listed)} prediction markets tracked"
                                    + (f" (first {limit} shown)" if len(listed) >= limit else ""),
                    "markets": listed,
                }
            where, arguments = f"p.{_quote(market)} = ?", [market_id]
            joined = " JOIN " in source
            if time_sql:
                floor = self._time_floor(connection, source, time_sql, days)
                if floor is not None:
                    where += f" AND {time_sql} >= ?"
                    arguments.append(floor)
            order = f" ORDER BY {time_sql} DESC" if time_sql else ""
            cursor = connection.execute(
                f"SELECT p.*{', ' + time_sql + ' AS run_time' if joined and time_sql else ''} "
                f"FROM {source} WHERE {where}{order} LIMIT ?",
                [*arguments, MAX_POINTS + 1],
            )
            names = [description[0] for description in cursor.description]
            rows = cursor.fetchall()
            # Newest first from the store, so a window over the cap keeps its latest rows.
            capped = len(rows) > MAX_POINTS
            rows = rows[:MAX_POINTS]
            if time_sql:
                rows.reverse()
            known = bool(rows) or connection.execute(
                f"SELECT 1 FROM {_quote(BOOKS_TABLE)} WHERE {_quote(market)} = ? LIMIT 1", (market_id,)
            ).fetchone() is not None
        finally:
            connection.close()
        if not known:
            raise HistoryError(
                f"no market {market_id!r} in the history store", hint='list them with action="books" and no market_id'
            )
        shown = _thin(rows, max(2, limit))
        # Columns that never vary are stated once instead of on every row.
        constant = {
            name: _cell(rows[0][index]) for index, name in enumerate(names)
            if len(rows) > 1 and all(row[index] == rows[0][index] for row in rows)
        }
        varying = [index for index, name in enumerate(names) if name not in constant]
        result: dict[str, Any] = {
            "market_id": market_id,
            "days": days,
            "rows_total": len(rows),
            "constant": constant,
            "columns": [names[index] for index in varying],
            "rows": [[_cell(row[index]) for index in varying] for row in shown],
        }
        notes = []
        if capped:
            notes.append(f"more than {MAX_POINTS} rows in the window: the newest {MAX_POINTS} were read; narrow days")
        if len(shown) < len(rows):
            notes.append(f"{len(shown)} of {len(rows)} rows shown, evenly spaced; raise limit for more")
        if notes:
            result["note"] = "; ".join(notes)
        result["summary_line"] = (
            f"{market_id}: {'the newest ' if capped else ''}{len(rows)} book rows in the last {days:g} days"
        )
        return result
