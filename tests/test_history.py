"""Offline tests for the read-only history reader (digital_oracle/history.py)."""

from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest import mock
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from digital_oracle.history import MAX_POINTS, HistoryError, HistoryStore, _thin


class HistoryCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "prices.sqlite")

    def create(self, script: str) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path)
        connection.executescript(script)
        return connection


class SchemaVariantTests(HistoryCase):
    """The reader adapts to the columns it finds instead of assuming one layout."""

    def test_iso_timestamps_on_the_table_itself(self) -> None:
        connection = self.create("CREATE TABLE series_points(metric_id TEXT, ts TEXT, value REAL, unit TEXT);")
        now = datetime.now(timezone.utc)
        for index in range(20):
            stamp = (now - timedelta(days=19 - index)).strftime("%Y-%m-%dT%H:%M:%SZ")
            connection.execute("INSERT INTO series_points VALUES('vix', ?, ?, 'pts')", (stamp, 15.0 + index))
        connection.commit()
        connection.close()
        series = HistoryStore(self.path).series("vix", days=5)
        self.assertEqual(series["points_total"], 6)
        self.assertEqual(series["last"], 34.0)
        self.assertEqual(series["unit"], "pts")

    def test_epoch_seconds_and_milliseconds(self) -> None:
        for scale in (1, 1000):
            with self.subTest(scale=scale):
                if os.path.exists(self.path):
                    os.remove(self.path)
                connection = self.create("CREATE TABLE series_points(metric TEXT, observed_at INTEGER, price REAL);")
                now = time.time()
                for index in range(10):
                    connection.execute("INSERT INTO series_points VALUES('btc', ?, ?)",
                                       (int((now - (9 - index) * 86400) * scale), 100.0 + index))
                connection.commit()
                connection.close()
                series = HistoryStore(self.path).series("btc", days=3.5)
                self.assertEqual(series["points_total"], 4)
                self.assertEqual((series["first"], series["last"]), (106.0, 109.0))

    def test_plain_dates(self) -> None:
        connection = self.create("CREATE TABLE series_points(series_id TEXT, date TEXT, value REAL);")
        today = datetime.now(timezone.utc).date()
        for index in range(10):
            connection.execute("INSERT INTO series_points VALUES('gold', ?, ?)",
                               ((today - timedelta(days=9 - index)).isoformat(), float(index)))
        connection.commit()
        connection.close()
        self.assertEqual(HistoryStore(self.path).series("gold", days=2)["points_total"], 3)

    def test_rows_dated_through_their_run(self) -> None:
        connection = self.create(
            """
            CREATE TABLE runs(id INTEGER PRIMARY KEY, started_at TEXT);
            CREATE TABLE series_points(run_id INTEGER, metric_id TEXT, value REAL);
            CREATE TABLE prediction_books(run_id INTEGER, market_id TEXT, yes_bid REAL, yes_ask REAL);
            """
        )
        now = datetime.now(timezone.utc)
        for index in range(12):
            stamp = (now - timedelta(days=11 - index)).strftime("%Y-%m-%d %H:%M:%S")
            connection.execute("INSERT INTO runs VALUES(?, ?)", (index + 1, stamp))
            connection.execute("INSERT INTO series_points VALUES(?, 'oas', ?)", (index + 1, 3.0 + index * 0.1))
            connection.execute("INSERT INTO prediction_books VALUES(?, 'M1', ?, ?)", (index + 1, 0.4, 0.42))
        connection.commit()
        connection.close()
        store = HistoryStore(self.path)
        series = store.series("oas", days=4)
        self.assertEqual(series["points_total"], 5)
        self.assertRegex(series["points"][0][0], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
        status = store.status()
        self.assertIsNotNone(status["tables"]["series_points"]["last"])
        books = store.books("M1", days=3)
        self.assertEqual(books["rows_total"], 4)
        self.assertIn("run_time", books["columns"])
        metrics = store.metrics()
        self.assertEqual(metrics["metrics"][0]["latest"], 4.1)

    def test_missing_tables_and_columns_are_named(self) -> None:
        self.create("CREATE TABLE runs(id INTEGER PRIMARY KEY, started_at TEXT);").close()
        store = HistoryStore(self.path)
        self.assertEqual(store.status()["missing_tables"], ["series_points", "prediction_books"])
        with self.assertRaises(HistoryError) as raised:
            store.metrics()
        self.assertIn("runs", raised.exception.hint)
        os.remove(self.path)
        self.create("CREATE TABLE series_points(a TEXT, b TEXT); CREATE TABLE prediction_books(x TEXT);").close()
        with self.assertRaises(HistoryError) as no_metric:
            store.metrics()
        self.assertIn("columns: a, b", no_metric.exception.hint)
        with self.assertRaises(HistoryError):
            store.series("anything")
        with self.assertRaises(HistoryError):
            store.books()

    def test_an_empty_store_answers_without_points(self) -> None:
        self.create(
            "CREATE TABLE series_points(metric_id TEXT, ts TEXT, value REAL);"
            "CREATE TABLE prediction_books(market_id TEXT, ts TEXT, probability REAL);"
        ).close()
        store = HistoryStore(self.path)
        self.assertEqual(store.metrics()["metrics"], [])
        self.assertEqual(store.books()["markets"], [])
        self.assertEqual(store.status()["tables"]["series_points"]["rows"], 0)
        with self.assertRaises(HistoryError):
            store.series("vix")


#: The layout the hosted collector writes (oracle-history, schema v1.0), copied from its database.
COLLECTOR_SCHEMA = """
CREATE TABLE runs(
  run_id TEXT PRIMARY KEY, started_at TEXT, finished_at TEXT, duration_ms INTEGER,
  ok_count INTEGER, err_count INTEGER, notes TEXT);
CREATE TABLE series_points(
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, ts_utc TEXT, category TEXT, source TEXT,
  metric_id TEXT, label TEXT, value REAL, unit TEXT, as_of TEXT, meta_json TEXT);
CREATE INDEX idx_sp_metric_ts ON series_points(metric_id, ts_utc);
CREATE TABLE prediction_books(
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, ts_utc TEXT, venue TEXT, market_id TEXT,
  event_slug TEXT, question TEXT, yes_prob REAL, volume_24h REAL, total_volume REAL,
  liquidity REAL, end_date TEXT, meta_json TEXT);
CREATE INDEX idx_pb_venue_mkt_ts ON prediction_books(venue, market_id, ts_utc);
CREATE TABLE raw_errors(
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, ts_utc TEXT, source TEXT, error TEXT);
"""


class CollectorSchemaTests(HistoryCase):
    """The four actions against the hosted collector's real layout.

    Its rows carry two times: ``ts_utc``, when the run collected them, and
    ``as_of``, the date the source stamped on the reading: empty for derived
    metrics, a bare date for daily series, sometimes ahead of the clock.
    """

    RUNS = 8  # one every six hours

    def setUp(self) -> None:
        super().setUp()
        connection = self.create(COLLECTOR_SCHEMA)
        now = datetime.now(timezone.utc).replace(microsecond=0)
        self.stamps = [(now - timedelta(hours=6 * (self.RUNS - 1 - index))).strftime("%Y-%m-%dT%H:%M:%SZ")
                       for index in range(self.RUNS)]
        ahead = (now + timedelta(days=9)).strftime("%Y-%m-%dT%H:%M:%SZ")
        for index, stamp in enumerate(self.stamps):
            run = f"run-{index}"
            connection.execute("INSERT INTO runs VALUES(?, ?, ?, 2400, 4, 0, '{}')", (run, stamp, stamp))
            points = (
                ("china_gold", "eastmoney", "AU9999", "上海金 Au99.99 (SGE)", 800.0 + index, "CNY/g", stamp[:10]),
                ("china_gold", "derived", "sge.premium_usd_oz", "上海金溢价", 30.0 + index, "USD/oz", None),
                ("btc_onchain", "mempool", "btc.hashrate", "BTC 全网算力", 970.0 + index, "EH/s", None),
                ("macro_market", "fred", "DFF", "Fed funds", 3.5, "%", ahead),
            )
            for category, source, metric, label, value, unit, as_of in points:
                connection.execute(
                    "INSERT INTO series_points(run_id, ts_utc, category, source, metric_id, label, value, unit, as_of)"
                    " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (run, stamp, category, source, metric, label, value, unit, as_of),
                )
            books = (
                ("polymarket", "691340", "ai-bubble-burst-by", "AI bubble burst in 2026?", 0.90 + index / 100),
                ("kalshi", "KXFEDDECISION-27JAN-H0", "KXFEDDECISION-27JAN", "Fed maintains rate", 0.195),
            )
            for venue, market, slug, question, probability in books[: 2 if index else 1]:
                connection.execute(
                    "INSERT INTO prediction_books(run_id, ts_utc, venue, market_id, event_slug, question, yes_prob,"
                    " volume_24h, total_volume, liquidity, end_date, meta_json)"
                    " VALUES(?, ?, ?, ?, ?, ?, ?, 1000.5, 50000.25, 2000.0, '2027-01-01T04:59:00Z', ?)",
                    (run, stamp, venue, market, slug, question, probability, '{"bid":0.9,"ask":0.92}'),
                )
        connection.commit()
        connection.close()
        self.store = HistoryStore(self.path)

    def test_status_spans_the_collection_times(self) -> None:
        status = self.store.status()
        self.assertEqual(status["missing_tables"], [])
        self.assertEqual(set(status["tables"]), {"runs", "series_points", "prediction_books", "raw_errors"})
        for table, rows in (("runs", self.RUNS), ("series_points", self.RUNS * 4),
                            ("prediction_books", self.RUNS * 2 - 1)):
            described = status["tables"][table]
            self.assertEqual(described["rows"], rows)
            self.assertEqual((described["first"], described["last"]), (self.stamps[0], self.stamps[-1]), table)
        self.assertEqual(status["tables"]["raw_errors"], {
            "columns": ["id", "run_id", "ts_utc", "source", "error"], "rows": 0,
        })
        self.assertIn(f"series_points {self.RUNS * 4} rows from {self.stamps[0]} to {self.stamps[-1]}",
                      status["summary_line"])

    def test_metrics_are_dated_by_collection_and_described(self) -> None:
        metrics = self.store.metrics()["metrics"]
        self.assertEqual([row["metric_id"] for row in metrics], ["AU9999", "DFF", "btc.hashrate", "sge.premium_usd_oz"])
        for row in metrics:
            self.assertEqual((row["points"], row["first"], row["last"]), (self.RUNS, self.stamps[0], self.stamps[-1]))
        self.assertEqual(metrics[0], {
            "metric_id": "AU9999", "points": self.RUNS, "first": self.stamps[0], "last": self.stamps[-1],
            "latest": 807.0, "unit": "CNY/g", "label": "上海金 Au99.99 (SGE)", "category": "china_gold",
            "source": "eastmoney",
        })
        self.assertIsInstance(metrics[2]["latest"], float)

    def test_the_metric_filter_reads_ids_labels_categories_and_sources(self) -> None:
        found = lambda text: [row["metric_id"] for row in self.store.metrics(contains=text)["metrics"]]  # noqa: E731
        self.assertEqual(found("hashrate"), ["btc.hashrate"])
        self.assertEqual(found("gold"), ["AU9999", "sge.premium_usd_oz"], "by category")
        self.assertEqual(found("溢价"), ["sge.premium_usd_oz"], "by label")
        self.assertEqual(found("mempool"), ["btc.hashrate"], "by source")
        self.assertEqual(found("china_"), ["AU9999", "sge.premium_usd_oz"], "the underscore is literal")
        self.assertEqual(found("no such thing"), [])

    def test_series_of_a_metric_whose_source_date_is_empty_ahead_or_coarse(self) -> None:
        for metric, last in (("btc.hashrate", 977.0), ("DFF", 3.5), ("AU9999", 807.0)):
            with self.subTest(metric=metric):
                series = self.store.series(metric, days=30)
                self.assertEqual(series["points_total"], self.RUNS)
                self.assertEqual([point[0] for point in series["points"]], self.stamps, "oldest first, by ts_utc")
                self.assertEqual(series["last"], last)
        series = self.store.series("btc.hashrate", days=30)
        self.assertEqual((series["unit"], series["label"]), ("EH/s", "BTC 全网算力"))
        self.assertEqual((series["first"], series["change"], series["high"]), (970.0, 7.0, 977.0))
        self.assertEqual(self.store.series("btc.hashrate", days=0.6)["points_total"], 3, "the window is in ts_utc")
        with self.assertRaises(HistoryError):
            self.store.series("btc.nothing")

    def test_books_list_each_market_with_its_newest_odds(self) -> None:
        listing = self.store.books()
        self.assertEqual(listing["markets"], [
            {"market_id": "691340", "rows": self.RUNS, "venue": "polymarket", "question": "AI bubble burst in 2026?",
             "yes_prob": 0.97, "last": self.stamps[-1]},
            {"market_id": "KXFEDDECISION-27JAN-H0", "rows": self.RUNS - 1, "venue": "kalshi",
             "question": "Fed maintains rate", "yes_prob": 0.195, "last": self.stamps[-1]},
        ])
        self.assertIn("2 prediction markets tracked", listing["summary_line"])

    def test_one_market_over_time(self) -> None:
        books = self.store.books("691340", days=7)
        self.assertEqual(books["rows_total"], self.RUNS)
        self.assertEqual(books["columns"], ["id", "run_id", "ts_utc", "yes_prob"])
        self.assertNotIn("run_time", books["columns"], "the table has its own time")
        self.assertEqual([row[2] for row in books["rows"]], self.stamps)
        self.assertEqual([row[3] for row in books["rows"]][-1], 0.97)
        self.assertEqual(books["constant"]["venue"], "polymarket")
        self.assertEqual(books["constant"]["end_date"], "2027-01-01T04:59:00Z")
        self.assertEqual(self.store.books("691340", days=0.6)["rows_total"], 3)
        with self.assertRaises(HistoryError):
            self.store.books("no-such-market")

    def test_a_listing_with_no_time_anywhere_still_names_the_markets(self) -> None:
        os.remove(self.path)
        connection = self.create("CREATE TABLE prediction_books(market_id TEXT, venue TEXT, yes_prob REAL);")
        connection.execute("INSERT INTO prediction_books VALUES('M1', 'kalshi', 0.4), ('M1', 'kalshi', 0.5)")
        connection.commit()
        connection.close()
        self.assertEqual(self.store.books()["markets"], [{"market_id": "M1", "rows": 2, "venue": "kalshi"}])


class BehaviourTests(HistoryCase):
    def fill(self, count: int) -> None:
        connection = self.create("CREATE TABLE series_points(metric_id TEXT, ts TEXT, value REAL, unit TEXT);")
        now = datetime.now(timezone.utc)
        rows = [("m", (now - timedelta(minutes=count - index)).strftime("%Y-%m-%dT%H:%M:%SZ"), float(index), "USD")
                for index in range(count)]
        connection.executemany("INSERT INTO series_points VALUES(?,?,?,?)", rows)
        connection.execute("INSERT INTO series_points VALUES('text', ?, 'n/a', NULL)",
                           (now.strftime("%Y-%m-%dT%H:%M:%SZ"),))
        connection.commit()
        connection.close()

    def test_long_series_are_thinned_evenly_and_keep_both_ends(self) -> None:
        self.fill(500)
        series = HistoryStore(self.path).series("m", days=1, limit=10)
        self.assertEqual(series["points_total"], 500)
        self.assertEqual(len(series["points"]), 10)
        self.assertEqual((series["points"][0][1], series["points"][-1][1]), (0.0, 499.0))
        self.assertEqual((series["low"], series["high"], series["change"]), (0.0, 499.0, 499.0))
        self.assertIn("10 of 500 points shown", series["note"])

    def test_a_window_with_too_many_points_says_so(self) -> None:
        self.fill(MAX_POINTS + 50)
        series = HistoryStore(self.path).series("m", days=5, limit=20)
        self.assertEqual(series["points_total"], MAX_POINTS)
        self.assertIn("narrow days", series["note"])

    def test_a_known_metric_outside_the_window_is_empty_not_unknown(self) -> None:
        connection = self.create("CREATE TABLE series_points(metric_id TEXT, ts TEXT, value REAL);")
        connection.execute("INSERT INTO series_points VALUES('old', '2020-01-01T00:00:00Z', 1.0)")
        connection.execute("INSERT INTO series_points VALUES('new', ?, 2.0)",
                           (datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),))
        connection.commit()
        connection.close()
        series = HistoryStore(self.path).series("old", days=7)
        self.assertEqual(series["points"], [])
        self.assertIn("no points in the last 7 days", series["summary_line"])

    def test_non_numeric_values_do_not_break_the_summary(self) -> None:
        self.fill(3)
        series = HistoryStore(self.path).series("text", days=1)
        self.assertEqual(series["points"][0][1], "n/a")
        self.assertNotIn("change", series)
        self.assertIn("non-numeric", series["summary_line"])

    def test_metric_filter_treats_wildcards_literally(self) -> None:
        connection = self.create("CREATE TABLE series_points(metric_id TEXT, ts TEXT, value REAL);")
        for name in ("a_b", "axb", "a%b"):
            connection.execute("INSERT INTO series_points VALUES(?, '2026-12-01T00:00:00Z', 1.0)", (name,))
        connection.commit()
        connection.close()
        store = HistoryStore(self.path)
        self.assertEqual([row["metric_id"] for row in store.metrics(contains="a_b")["metrics"]], ["a_b"])
        self.assertEqual([row["metric_id"] for row in store.metrics(contains="%")["metrics"]], ["a%b"])
        self.assertEqual(len(store.metrics(limit=2)["metrics"]), 2)

    def test_long_cells_and_blobs_are_cut(self) -> None:
        connection = self.create("CREATE TABLE prediction_books(market_id TEXT, ts TEXT, book TEXT, blob BLOB);")
        for index in range(2):
            connection.execute("INSERT INTO prediction_books VALUES('M', ?, ?, ?)",
                               (f"2026-12-0{index + 1}T00:00:00Z", "x" * (5000 + index), b"\x00" * (10 + index)))
        connection.commit()
        connection.close()
        books = HistoryStore(self.path).books("M", days=3650)
        row = dict(zip(books["columns"], books["rows"][0]))
        self.assertLessEqual(len(row["book"]), 600)
        self.assertEqual(row["blob"], "<10 bytes>")

    def test_the_store_never_writes(self) -> None:
        self.fill(3)
        before = Path(self.path).read_bytes()
        store = HistoryStore(self.path)
        store.status()
        store.metrics()
        store.series("m")
        self.assertEqual(Path(self.path).read_bytes(), before)
        self.assertEqual([name for name in os.listdir(self.tmp.name)], ["prices.sqlite"], "no journal left behind")
        connection = store._connect()
        try:
            for statement in ("INSERT INTO series_points VALUES('x', 'y', 1, 'z')", "DROP TABLE series_points",
                              "CREATE TABLE t(a)"):
                with self.subTest(statement=statement), self.assertRaises(sqlite3.OperationalError):
                    connection.execute(statement)
        finally:
            connection.close()

    def test_a_missing_file_is_unavailable_not_created(self) -> None:
        store = HistoryStore(os.path.join(self.tmp.name, "absent.sqlite"))
        self.assertFalse(store.available)
        with self.assertRaises(HistoryError) as raised:
            store.status()
        self.assertIn("oracle_snapshot", raised.exception.hint)
        self.assertFalse(os.path.exists(store.path), "opening read-only must not create the file")

    def test_paths_with_awkward_characters(self) -> None:
        folder = os.path.join(self.tmp.name, "my data #1 ?x")
        os.makedirs(folder)
        self.path = os.path.join(folder, "prices.sqlite")
        self.fill(2)
        self.assertEqual(HistoryStore(self.path).series("m", days=1)["points_total"], 2)

    def test_thinning(self) -> None:
        rows = list(range(100))
        self.assertEqual(_thin(rows, 200), rows)
        self.assertEqual(_thin(rows, 3), [0, 50, 99])
        self.assertEqual(_thin(rows, 1), [99])
        self.assertEqual(_thin([], 5), [])


if __name__ == "__main__":
    unittest.main()


class CapTests(HistoryCase):
    """A window with more rows than the reader will load keeps its latest rows, and says so."""

    def fill(self, rows: int) -> None:
        connection = self.create(
            """
            CREATE TABLE runs(id INTEGER PRIMARY KEY, started_at TEXT);
            CREATE TABLE series_points(run_id INTEGER, metric_id TEXT, value REAL);
            CREATE TABLE prediction_books(run_id INTEGER, market_id TEXT, yes_bid REAL);
            """
        )
        now = datetime.now(timezone.utc)
        for index in range(rows):
            stamp = (now - timedelta(minutes=10 * (rows - 1 - index))).strftime("%Y-%m-%dT%H:%M:%SZ")
            connection.execute("INSERT INTO runs VALUES(?, ?)", (index + 1, stamp))
            connection.execute("INSERT INTO series_points VALUES(?, 'vix', ?)", (index + 1, float(index)))
            connection.execute("INSERT INTO prediction_books VALUES(?, 'M1', ?)", (index + 1, float(index)))
        connection.commit()
        connection.close()

    def test_series_over_the_cap_ends_at_the_latest_point(self) -> None:
        self.fill(30)
        with mock.patch("digital_oracle.history.MAX_POINTS", 10):
            series = HistoryStore(self.path).series("vix", days=30, limit=10)
        self.assertEqual(series["points_total"], 10)
        self.assertEqual([point[1] for point in series["points"]], [float(value) for value in range(20, 30)])
        self.assertEqual((series["first"], series["last"]), (20.0, 29.0))
        self.assertIn("the newest 10 were read", series["note"])

    def test_books_over_the_cap_end_at_the_latest_row_and_say_so(self) -> None:
        self.fill(30)
        with mock.patch("digital_oracle.history.MAX_POINTS", 10):
            books = HistoryStore(self.path).books("M1", days=30, limit=10)
        self.assertEqual(books["rows_total"], 10)
        bid = books["columns"].index("yes_bid")
        self.assertEqual([row[bid] for row in books["rows"]], [float(value) for value in range(20, 30)])
        self.assertIn("the newest 10 were read", books["note"])
        self.assertIn("the newest 10 book rows", books["summary_line"])

    def test_under_the_cap_nothing_is_said_about_it(self) -> None:
        self.fill(12)
        store = HistoryStore(self.path)
        self.assertNotIn("note", store.series("vix", days=30, limit=50))
        self.assertNotIn("note", store.books("M1", days=30, limit=50))
        self.assertEqual(store.series("vix", days=30)["last"], 11.0)

    def test_a_query_past_its_time_budget_is_interrupted_not_left_running(self) -> None:
        connection = self.create("CREATE TABLE series_points(metric_id TEXT, ts TEXT, value REAL);")
        connection.execute(
            "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 60000) "
            "INSERT INTO series_points SELECT 'm' || (i % 500), '2026-12-01T00:00:00Z', i FROM n"
        )
        connection.commit()
        connection.close()
        self.assertEqual(len(HistoryStore(self.path).metrics(limit=5)["metrics"]), 5)
        with self.assertRaises(sqlite3.OperationalError) as raised:
            HistoryStore(self.path, query_seconds=-1.0).metrics(limit=5)
        self.assertIn("interrupt", str(raised.exception).lower())
