from datetime import date
import unittest
from unittest.mock import patch

import pandas as pd

from pipeline import sec_financials as sec, stocks


def fact(start, end, val, filed, form="10-Q"):
    return {"start": start, "end": end, "val": val, "filed": filed, "form": form}


def usd(*entries):
    return {"units": {"USD": list(entries)}}


class SECFilingTests(unittest.TestCase):
    def test_fallback_covers_the_stock_catalog(self):
        self.assertEqual(set(sec.CIKS), set(stocks.CATALOG))

    def test_annual_minus_nine_months_and_filing_cutoff(self):
        # Apple's fiscal Q4 ends September 26, as reported in the FY2026 10-K.
        start = "2025-09-28"
        nine_months = fact(start, "2026-06-27", 116_996, "2026-07-31")
        annual = fact(start, "2026-09-26", 145_097, "2026-11-03", "10-K")
        revised_prior = fact(start, "2026-06-27", 117_000, "2026-12-04", "10-Q/A")
        wrong_fiscal_start = fact("2025-10-01", "2026-06-27", 11, "2026-11-02")
        trailing_10q = fact("2025-09-28", "2026-09-26", 9, "2026-11-04")

        entries = [nine_months, annual, wrong_fiscal_start, trailing_10q, revised_prior]
        quarter = date(2026, 9, 26)
        self.assertNotIn(quarter, sec._quarter_values(entries, date(2026, 11, 2)))
        self.assertEqual(sec._quarter_values(entries, date(2026, 12, 11))[quarter], 28_101)

    def test_ytd_financials_fill_newest_quarter_and_preserve_yahoo(self):
        first = fact("2026-01-26", "2026-04-26", 50_344, "2026-05-27")
        second = fact("2026-01-26", "2026-07-26", 74_421, "2026-08-26")
        third = fact("2026-01-26", "2026-10-25", 122_675, "2026-12-09")
        gaap = {
            "Revenues": usd(fact("2026-04-27", "2026-07-26", 96_221, "2026-08-26"),
                            fact("2026-07-27", "2026-10-25", 115_844, "2026-12-09")),
            "OperatingIncomeLoss": usd(fact("2026-04-27", "2026-07-26", 63_734, "2026-08-26"),
                                       fact("2026-07-27", "2026-10-25", 77_520, "2026-12-09")),
            "NetCashProvidedByUsedInOperatingActivities": usd(first, second, third),
            "PaymentsToAcquireProductiveAssets": usd({**first, "val": 1_757}, {**second, "val": 4_434},
                                                     {**third, "val": 8_856}),
        }
        # Only the prior quarter exists in Yahoo's income table.
        july, october = pd.to_datetime(["2026-07-31", "2026-10-31"])
        income = pd.DataFrame({july: {"Total Revenue": 96_220}})
        with patch.object(sec, "company_facts", return_value=gaap):
            result, cashflow = sec.backfill_statements("NVDA", income, pd.DataFrame(), "2026-12-11T23:00:00Z")

        self.assertEqual(result.columns.tolist(), [july, october])
        self.assertEqual(result.at["Total Revenue", july], 96_220)
        self.assertEqual(result.at["Total Revenue", october], 115_844)
        self.assertEqual(result.at["Operating Income", october], 77_520)
        self.assertEqual(cashflow.at["Operating Cash Flow", july], 24_077)
        self.assertEqual(cashflow.at["Operating Cash Flow", october], 48_254)
        self.assertEqual(cashflow.at["Capital Expenditure", october], -4_422)

    def test_partial_or_non_usd_facts_do_not_add_new_quarters(self):
        report = fact("2026-04-01", "2026-06-30", 25, "2026-07-25")
        gaap = {"Revenues": usd(report), "OperatingIncomeLoss": usd(report),
                "NetCashProvidedByUsedInOperatingActivities": usd(report),
                "PaymentsToAcquirePropertyPlantAndEquipment": {"units": {"EUR": [report]}}}
        income, cashflow = pd.DataFrame(), pd.DataFrame()
        with patch.object(sec, "company_facts", return_value=gaap):
            filled_income, filled_cashflow = sec.backfill_statements(
                "TSLA", income, cashflow, "2026-12-11T23:00:00Z")
        self.assertIs(filled_income, income)
        self.assertIs(filled_cashflow, cashflow)


if __name__ == "__main__":
    unittest.main()
