"""Which Screener page is used when the consolidated one is out of date. Run: python -m unittest discover tests"""
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from core.screener_client import ScreenerClient, is_outdated  # noqa: E402


def rows(age: int, n: int = 5, q_age: int | None = None, price_box: bool = True):
    d = lambda k: (date.today() - timedelta(days=k)).isoformat()  # noqa: E731
    out = [{"kind": "A", "period_end": d(age + 365 * i), "eps": 1.0} for i in range(n)]
    out += [{"kind": "B", "period_end": d(age + 365 * i), "equity": 10.0} for i in range(n)]
    if q_age is not None:
        out += [{"kind": "Q", "period_end": d(q_age), "eps": 1.0}]
    if price_box:
        out += [{"kind": "S", "period_end": d(0), "equity": 5.0}]
    return out


class Client(ScreenerClient):
    def __init__(self, con, std):
        self.pages, self.calls = {"consolidated": con, "standalone": std}, 0

    def _page_rows(self, path):
        self.calls += 1
        return self.pages["consolidated" if path.endswith("/consolidated/") else "standalone"]


class Basis(unittest.TestCase):
    def pick(self, con, std):
        return Client(con, std).fetch("X")[1]

    def test_current_consolidated_is_kept_with_one_request(self):
        c = Client(rows(270, q_age=88), rows(270, q_age=88))
        self.assertEqual((c.fetch("X")[1], c.calls), ("consolidated", 1))

    def test_share_count_comes_from_the_other_page_if_blank(self):
        r, basis = Client(rows(270, q_age=88, price_box=False), rows(270, q_age=88)).fetch("X")
        self.assertEqual((basis, sum(x["kind"] == "S" for x in r)), ("consolidated", 1))

    def test_abandoned_consolidated(self):
        self.assertEqual(self.pick(rows(4000), rows(270, q_age=88)), "standalone")

    def test_fresh_quarters_do_not_hide_old_annual_accounts(self):
        self.assertEqual(self.pick(rows(3500, q_age=88), rows(270, q_age=88)), "standalone")

    def test_old_quarters_only(self):
        self.assertEqual(self.pick(rows(270, q_age=400), rows(270, q_age=88)), "standalone")

    def test_consolidated_kept_when_standalone_is_no_better(self):
        self.assertEqual(self.pick(rows(900), rows(900)), "consolidated")
        self.assertEqual(self.pick(rows(900), []), "consolidated")

    def test_only_standalone_exists(self):
        self.assertEqual(self.pick([], rows(270)), "standalone")
        self.assertEqual(self.pick([], []), "")

    def test_year_end_is_not_outdated_before_next_results(self):
        self.assertFalse(is_outdated(rows(425, q_age=60)))


if __name__ == "__main__":
    unittest.main()
