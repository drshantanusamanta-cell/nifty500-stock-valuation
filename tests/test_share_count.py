"""Shares used for book value per share. Run: python -m unittest discover tests"""
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from core.features import _events  # noqa: E402


def fund(years, eps, profit, equity, cap, now, extra=()):
    r = []
    for y, e, p, q, c in zip(years, eps, profit, equity, cap):
        r += [{"kind": "A", "period_end": f"{y}-03-31", "eps": e, "net_profit": p},
              {"kind": "B", "period_end": f"{y}-03-31", "equity": q, "share_cap": c}]
    r += [{"kind": "B", "period_end": d, "equity": q, "share_cap": c} for d, q, c in extra]
    if now:
        r.append({"kind": "S", "period_end": "2026-12-20", "equity": now})
    return pd.DataFrame(r, columns=["kind", "period_end", "eps", "net_profit", "payout_pct", "equity", "share_cap"])


def bv(f, ca=None):
    return [round(x, 2) for x in _events(f, ca)[1]["value"]]


def event(day, kind, factor, subject):
    return pd.DataFrame([{"ex_date": pd.Timestamp(day), "kind": kind, "factor": factor, "subject": subject}])


Y = [2024, 2025, 2026]


class ShareCount(unittest.TestCase):
    def test_minority_interest_does_not_double_the_count(self):  # like GRASIM: profit / EPS = 200, real = 80
        self.assertEqual(bv(fund(Y, [1, 1, 1], [200] * 3, [800] * 3, [16] * 3, 80)), [10, 10, 10])

    def test_new_shares_only_affect_later_dates(self):  # like RBLBANK
        f = fund(Y, [1, 1, 1], [60] * 3, [600] * 3, [600] * 3, 150, [("2026-09-30", 3000, 1500)])
        self.assertEqual(bv(f), [10, 10, 10, 20])

    def test_bonus_between_balance_sheets(self):
        f = fund(Y, [1, 1, 1], [100] * 3, [1000] * 3, [50, 50, 100], 100)
        self.assertEqual(bv(f, event("2025-08-01", "bonus", 0.5, "Bonus 1:1")), [10, 10, 10])

    def test_bonus_with_split_uses_only_the_bonus_part(self):
        f = fund(Y, [1, 1, 1], [100] * 3, [1000] * 3, [50, 50, 100], 100)
        self.assertEqual(bv(f, event("2025-08-01", "bonus+split", 0.1, "Bonus 1:1/Face Value Split")), [10, 10, 10])

    def test_bonus_after_last_balance_sheet_is_not_counted_twice(self):  # like BOSCHLTD, Dec 2026
        f = fund(Y, [1, 1, 1], [100] * 3, [1000] * 3, [25] * 3, 100)
        self.assertEqual(bv(f, event("2026-12-10", "bonus", 0.25, "Bonus 3:1")), [10, 10, 10])

    def test_wrong_capital_figure_falls_back_to_stable_estimate(self):
        self.assertEqual(bv(fund(Y, [1, 1, 1], [100] * 3, [1000] * 3, [1, 50, 50], 100)), [10, 10, 10])

    def test_one_odd_profit_year_is_ignored(self):
        self.assertEqual(bv(fund(Y, [1, 1, 1], [100, 900, 100], [1000] * 3, [50] * 3, 100)), [10, 10, 10])

    def test_old_data_without_share_capital_still_works(self):
        f = fund(Y, [1, 1, 1], [100] * 3, [1000] * 3, [None] * 3, 100)
        self.assertEqual(bv(f), [10, 10, 10])
        self.assertEqual(bv(f.drop(columns="share_cap")), [10, 10, 10])

    def test_existing_database_gets_the_new_column(self):
        from core import storage
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.db"
            with sqlite3.connect(p) as c:
                c.execute("CREATE TABLE fundamentals (symbol TEXT NOT NULL, kind TEXT NOT NULL, period_end TEXT NOT NULL,"
                          " eps REAL, net_profit REAL, payout_pct REAL, equity REAL, PRIMARY KEY (symbol, kind, period_end))")
            c.close()
            s = storage.Storage.__new__(storage.Storage)
            s.db_path = p
            s._init()
            s._init()
            with s.connect() as c:
                self.assertIn("share_cap", [r["name"] for r in c.execute("PRAGMA table_info(fundamentals)")])
            c.close()


if __name__ == "__main__":
    unittest.main()
