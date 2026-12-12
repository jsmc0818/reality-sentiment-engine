import copy
from datetime import date, datetime, timezone
import json
import unittest
from unittest.mock import patch

from pipeline import inference_cycle as cycle


class InferenceCycleTest(unittest.TestCase):
    def test_rankings_sums_other_and_omits_incomplete_week(self):
        start, end = date(2026, 5, 11), date(2026, 5, 24)
        rows = [
            {"date": day.isoformat(), "model_permaslug": model, "total_tokens": count}
            for day in cycle.dates(start, end - cycle.DAY)
            for model, count in (("lab/model", "100"), ("other", "25"))
        ]
        stamp = "2026-05-25T02:00:00Z"
        payload = {"meta": {"start_date": start.isoformat(), "end_date": end.isoformat(), "as_of": stamp}, "data": rows}
        self.assertEqual(cycle.rankings_weeks(payload, start, end), ({date(2026, 5, 17): "875"}, stamp))
        rows.append(rows[0])
        with self.assertRaisesRegex(ValueError, "duplicate"):
            cycle.rankings_weeks(payload, start, end)

    def test_refresh_preserves_unavailable_source_rows_and_paid_scope(self):
        prior = json.loads(cycle.OUTPUT.read_text())
        original = copy.deepcopy(prior)
        previous = prior["weeks"][-1]
        last = date.fromisoformat(previous["week_end"]) + cycle.WEEK
        equities = {date.fromisoformat(row["week_end"]): (row["equity_date"], row["adjusted_closes"]) for row in prior["weeks"]}
        equities[last] = ((last - 2 * cycle.DAY).isoformat(), previous["adjusted_closes"])
        now = datetime.combine(last + 2 * cycle.DAY, datetime.min.time(), timezone.utc)
        with patch.object(cycle, "equity_history", return_value=equities), \
             patch.object(cycle, "price_history", side_effect=ValueError("unavailable")), \
             patch.object(cycle, "rankings_history", side_effect=ValueError("unavailable")), \
             self.assertLogs(cycle.log, "WARNING"):
            published = cycle.refresh(prior, now, "fixture")
        self.assertEqual(prior, original)
        self.assertEqual(published["weeks"][:-1], prior["weeks"])
        self.assertEqual(published["weeks"][-1]["week_end"], last.isoformat())
        self.assertIsNone(published["weeks"][-1]["tpi"])
        self.assertIsNone(published["weeks"][-1]["rankings_tokens"])
        self.assertIsNone(published["weeks"][-1]["paid_sample"])

    def test_publication_requires_same_week_prices_for_all_eight_tickers(self):
        publication = json.loads(cycle.OUTPUT.read_text())
        publication["weeks"][-1]["adjusted_closes"].pop("NVDA")
        with self.assertRaisesRegex(ValueError, "Incomplete stock prices"):
            cycle.validate(publication)
