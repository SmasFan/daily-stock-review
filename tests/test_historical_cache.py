import datetime
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from historical_cache import load_cached_kline


def kline(start: str, n: int, close: float = 10.0):
    first = datetime.date.fromisoformat(start)
    dates = [(first + datetime.timedelta(days=i)).isoformat() for i in range(n)]
    return {"dates": dates, "opens": [close] * n, "closes": [close] * n,
            "highs": [close] * n, "lows": [close] * n, "volumes": [1.0] * n}


class CacheSelectionTests(unittest.TestCase):
    def test_long_history_beats_fresher_short_cache(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "kline_600036.json").write_text(json.dumps(kline("2025-09-01", 320)))
            (root / "kline_long_600036_3200.json").write_text(
                json.dumps(kline("2013-10-23", 3196)))
            chosen = load_cached_kline("600036", tmp, "2026-12-24")
            self.assertEqual(len(chosen["dates"]), 3196)
            self.assertEqual(chosen["dates"][0], "2013-10-23")

    def test_equal_length_prefers_end_date(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "kline_long_600036_3200.json").write_text(
                json.dumps(kline("2025-01-01", 300)))
            (root / "kline_600036.json").write_text(json.dumps(kline("2025-02-01", 300)))
            chosen = load_cached_kline("600036", tmp, "2026-01-01")
            self.assertEqual(chosen["dates"][0], "2025-02-01")


if __name__ == "__main__":
    unittest.main()
