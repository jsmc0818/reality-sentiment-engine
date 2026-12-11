"""Recover discrete income and cash-flow quarters from SEC Company Facts."""

from collections import defaultdict
from datetime import date, timedelta
import logging
import math
import os

import pandas as pd
import requests


CIKS = {
    "MSFT": "0000789019", "NVDA": "0001045810", "GOOGL": "0001652044",
    "AMZN": "0001018724", "META": "0001326801", "AAPL": "0000320193", "TSLA": "0001318605",
}
INCOME_TAGS = {
    "Total Revenue": ("RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet"),
    "Operating Income": ("OperatingIncomeLoss",),
}
CASHFLOW_TAGS = {
    "Operating Cash Flow": ("NetCashProvidedByUsedInOperatingActivities",),
    "Capital Expenditure": ("PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"),
    "Stock Based Compensation": ("ShareBasedCompensation",),
}
FORMS = {"10-Q", "10-Q/A", "10-K", "10-K/A"}
REQUIRED = INCOME_TAGS.keys() | {"Operating Cash Flow", "Capital Expenditure"}
log = logging.getLogger(__name__)


def company_facts(symbol):
    """Use the operator contact only in the SEC request header."""
    contact = os.getenv("SEC_CONTACT_EMAIL", "").strip()
    if not contact:
        return {}
    cik = CIKS[symbol]
    url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
    try:
        response = requests.get(url, timeout=(5, 20), allow_redirects=False,
                                headers={"User-Agent": f"Reality Sentiment Engine/1.0 {contact}"})
        response.raise_for_status()
        data = response.json()
        gaap = data["facts"]["us-gaap"]
        if str(data["cik"]).zfill(10) != cik or not isinstance(gaap, dict):
            raise ValueError("unexpected SEC issuer or facts")
        return gaap
    except requests.HTTPError as error:
        status = error.response.status_code if error.response is not None else "unknown"
        log.warning("%s SEC Company Facts HTTP %s", symbol, status)
    except (requests.RequestException, KeyError, TypeError, ValueError) as error:
        log.warning("%s SEC Company Facts failed: %s", symbol, type(error).__name__)
    return {}


def _quarter_values(entries, as_of):
    # Each span can appear in multiple filings, including as a comparative or a restatement.
    spans = defaultdict(lambda: defaultdict(dict))
    earliest = as_of - timedelta(days=800)
    for fact in entries:
        form, amount = fact.get("form"), fact.get("val")
        if form not in FORMS or type(amount) not in (int, float) or not math.isfinite(amount):
            continue
        try:
            start, end, filed = (date.fromisoformat(fact[key]) for key in ("start", "end", "filed"))
        except (KeyError, TypeError, ValueError):
            continue
        # A 10-Q may also present rolling 12-month cash flow. Only a 10-K supplies a fiscal year.
        max_days = 390 if form.startswith("10-K") else 310
        if not earliest <= end <= filed <= as_of or not 70 <= (end - start).days + 1 <= max_days:
            continue
        version = filed, fact.get("accn") or ""
        spans[start][end].setdefault(version, set()).add(amount)

    direct, derived = defaultdict(set), defaultdict(set)
    for start, periods in spans.items():
        prior_end = None
        for end, versions in sorted(periods.items()):
            version = max(versions)
            amounts = versions[version]
            if 70 <= (end - start).days + 1 <= 110:
                direct[end].update(amounts)
            elif prior_end is not None and 70 <= (end - prior_end).days <= 110:
                # Subtract the prior cumulative filing for this same fiscal-year start.
                prior_versions = periods[prior_end]
                prior = max((v for v in prior_versions if v[0] <= version[0]), default=None)
                if prior is not None and len(amounts) == len(prior_versions[prior]) == 1:
                    derived[end].add(next(iter(amounts)) - next(iter(prior_versions[prior])))
            prior_end = end

    quarters = {}
    for end in direct.keys() | derived.keys():
        amounts = direct.get(end) or derived[end]
        if len(amounts) == 1:
            quarters[end] = next(iter(amounts))
    return quarters


def _filed_quarters(gaap, as_of):
    quarters = defaultdict(dict)
    for field, tags in (INCOME_TAGS | CASHFLOW_TAGS).items():
        for tag in tags:
            entries = gaap.get(tag, {}).get("units", {}).get("USD", ())
            for end, amount in _quarter_values(entries, as_of).items():
                if field == "Capital Expenditure":
                    if amount < 0:
                        continue
                    amount = -amount
                if field != "Total Revenue" or amount > 0:
                    quarters[end].setdefault(field, amount)
    return quarters


def _statement_date(end, known_dates):
    """Keep an existing Yahoo label for the same 52/53-week fiscal quarter."""
    day = pd.Timestamp(end)
    week = pd.Timedelta(days=7)
    match = min(known_dates, key=lambda known: abs(known - day), default=None)
    if match is not None and abs(match - day) <= week:
        return match
    offset = pd.offsets.MonthEnd()
    month_end = min((offset.rollback(day), offset.rollforward(day)), key=lambda d: abs(d - day))
    return month_end if abs(month_end - day) <= week else day


def backfill_statements(symbol, income, cashflow, collected):
    """Fill missing statement cells and add complete filed quarters Yahoo omitted."""
    as_of = pd.to_datetime(collected, utc=True).date()
    gaap = company_facts(symbol)
    if not gaap:
        return income, cashflow

    known = pd.DatetimeIndex(income.columns).union(pd.DatetimeIndex(cashflow.columns))
    filed = {}
    quarters = _filed_quarters(gaap, as_of)
    # Four quarters feed the totals, and a fifth supports year-over-year comparisons.
    for end, fields in sorted(quarters.items(), reverse=True):
        target = _statement_date(end, known)
        if target.date() <= as_of and (target in known or REQUIRED <= fields.keys()):
            filed.setdefault(target, fields)
            if len(filed) == 5:
                break
    if not filed:
        return income, cashflow

    table = pd.DataFrame(filed, dtype=float)
    income_fill = table.reindex(index=list(INCOME_TAGS))
    cashflow_fill = table.reindex(index=list(CASHFLOW_TAGS))
    income_updates = income_fill.where(income.reindex_like(income_fill).isna()).dropna(axis=1, how="all")
    cashflow_updates = cashflow_fill.where(cashflow.reindex_like(cashflow_fill).isna()).dropna(axis=1, how="all")
    filled_dates = income_updates.columns.union(cashflow_updates.columns)
    if filled_dates.empty:
        return income, cashflow
    log.info("%s SEC filled quarterly facts for %s", symbol, ", ".join(filled_dates.strftime("%Y-%m-%d")))
    return income.combine_first(income_updates), cashflow.combine_first(cashflow_updates)
