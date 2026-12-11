import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import numpy as np
import pandas as pd

from pipeline import stocks


class StockEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.payload = json.loads((Path(__file__).resolve().parents[1] / "data/stocks.json").read_text())

    def test_quarter_observations_must_reconcile(self):
        payload = copy.deepcopy(self.payload)
        next(s for s in payload["stocks"] if s["financials"])["financials"]["quarters"][0]["revenue"] += 1000
        with self.assertRaises(ValueError):
            stocks.validate(payload)

    def test_unknown_fields_and_nan_are_rejected(self):
        payload = copy.deepcopy(self.payload)
        payload["stocks"][0]["provider_response"] = {"private": "not permitted"}
        with self.assertRaises(ValueError):
            stocks.validate(payload)
        payload = copy.deepcopy(self.payload)
        payload["stocks"][0]["market"]["mood"] = float("nan")
        with self.assertRaises(ValueError):
            stocks.validate(payload)

    def test_yahoo_quarterly_total_revenue_fills_only_matching_missing_values(self):
        dates = pd.to_datetime(["2026-09-30", "2026-06-30", "2026-03-31", "2025-12-31"])
        income = pd.DataFrame([[63504, 59794, 55426, 59093]], columns=dates, index=["Operating Revenue"])
        ticker = Mock(ticker="META", quarterly_income_stmt=income)
        latest = {"asOfDate": "2026-09-30", "periodType": "3M", "currencyCode": "USD",
                  "restatedValue": {"raw": 64601}}
        points = [
            latest,
            {**latest, "asOfDate": "2026-06-30", "reportedValue": {"raw": 60801}},
            {**latest, "asOfDate": "2026-03-31", "currencyCode": "EUR"},
            {**latest, "asOfDate": "2025-12-31", "periodType": "12M"},
            {**latest, "asOfDate": "2025-09-30"},
        ]
        ticker._data.get_raw_json.return_value = {"timeseries": {"result": [
            {"meta": {"symbol": ["META"]}, "EQ2CG_3M": points},
            {"meta": {"symbol": ["MSFT"]}, "EQ2CG_3M": [{**latest, "restatedValue": {"raw": 1}}]},
        ]}}

        filled = stocks.quarterly_income(ticker, "2026-12-11T11:48:00+00:00")
        self.assertEqual(filled.columns.tolist(), dates.tolist())
        self.assertEqual(filled.loc["Total Revenue"].iloc[:2].tolist(), [64601, 60801])
        self.assertTrue(filled.loc["Total Revenue"].iloc[2:].isna().all())
        self.assertNotIn("Total Revenue", income.index)

        income.loc["Total Revenue"] = [65000, np.nan, 56311, 59893]
        filled = stocks.quarterly_income(ticker, "2026-12-11T11:48:00+00:00")
        self.assertEqual(filled.loc["Total Revenue"].tolist(), [65000, 60801, 56311, 59893])

        ticker._data.get_raw_json.reset_mock()
        ticker.quarterly_income_stmt = filled
        self.assertIs(stocks.quarterly_income(ticker, "2026-12-11T11:48:00+00:00"), filled)
        ticker._data.get_raw_json.assert_not_called()

    def test_incomplete_cash_flow_quarter_cannot_be_filled_with_zero(self):
        s = next(s for s in self.payload["stocks"] if s["financials"])["financials"]
        dates = pd.to_datetime([q["end"] for q in s["quarters"]])
        income = pd.DataFrame({d: {"Total Revenue": q["revenue"], "Operating Income": q["operating_income"]}
                               for d, q in zip(dates, s["quarters"])})
        cashflow = pd.DataFrame({d: {"Operating Cash Flow": q["cfo"], "Capital Expenditure": -q["capex"]}
                                for d, q in zip(dates, s["quarters"])})
        with self.assertRaisesRegex(ValueError, "align"):
            stocks.financials(income, cashflow.drop(columns=dates[0]), pd.DataFrame())

    def test_market_mood_has_direction_and_is_not_inverse_volatility(self):
        dates = pd.bdate_range("2025-01-01", periods=300)
        benchmark = pd.Series(100.0, index=dates)
        rising = pd.DataFrame({"Close": np.linspace(100, 200, 300), "Volume": 1000}, index=dates)
        falling = rising.copy()
        falling["Close"] = np.linspace(200, 100, 300)
        up = stocks.market_evidence(rising, benchmark)
        down = stocks.market_evidence(falling, benchmark)
        self.assertGreater(up["mood"], 70)
        self.assertLess(down["mood"], 30)
        self.assertEqual(up["history"][-1]["pressure"], up["mood"])
        self.assertTrue(all(0 <= point["pressure"] <= 100 for point in down["history"]))

    def test_invalid_update_preserves_last_good_publication(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(stocks, "ROOT", Path(directory)):
            stocks.publish(self.payload)
            prior = (Path(directory) / "stocks.json").read_bytes()
            bad = copy.deepcopy(self.payload)
            next(s for s in bad["stocks"] if s["financials"])["financials"]["capex"] = -1
            with self.assertRaises(ValueError):
                stocks.publish(bad)
            self.assertEqual((Path(directory) / "stocks.json").read_bytes(), prior)


if __name__ == "__main__":
    unittest.main()
