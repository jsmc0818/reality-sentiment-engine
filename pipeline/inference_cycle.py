"""Build the dated public AI Inference Cycle series."""

import argparse
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
import json
import logging
import math
import os
from pathlib import Path

from config import MAG7_TICKERS

OUTPUT = Path(__file__).resolve().parents[1] / "data" / "ai_inference_cycle.json"
FIRST_WEEK = date(2026, 5, 17)
DAY = timedelta(days=1)
WEEK = 7 * DAY
TICKERS = [*MAG7_TICKERS, "SPY"]
# This is the public snapshot list used by tokenpriceindex.com/data.
TPI_URL = "https://tokenpriceindex.com/api/apps/69f9457503c2a2cabcbda11e/entities/TPISnapshot"
RANKINGS_URL = "https://openrouter.ai/api/v1/datasets/rankings-daily"
log = logging.getLogger(__name__)


def dates(start, end, step=DAY):
    while start <= end:
        yield start
        start += step


def parse_date(value):
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("Expected a date in YYYY-MM-DD format")
    return parsed


def timestamp(value):
    parsed = datetime.fromisoformat(value)
    if not value.endswith("Z") or parsed.utcoffset() != timedelta(0):
        raise ValueError("Expected a UTC timestamp")
    return parsed


def positive(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def token_integer(value):
    if not isinstance(value, str) or not value.isascii() or not value.isdecimal():
        raise ValueError("Expected an integer token count")
    return int(value)


def validate(publication):
    if (set(publication) != {"schema_version", "rankings_as_of", "weeks"}
            or publication["schema_version"] != 1 or not publication["weeks"]):
        raise ValueError("Invalid inference cycle publication")
    has_rankings = False
    for i, row in enumerate(publication["weeks"]):
        if set(row) != {"week_end", "equity_date", "adjusted_closes", "tpi", "rankings_tokens", "paid_sample"}:
            raise ValueError("Unexpected inference cycle fields")
        week = parse_date(row["week_end"])
        quote_date = parse_date(row["equity_date"])
        if week != FIRST_WEEK + i * WEEK or not week - 6 * DAY <= quote_date <= week - 2 * DAY:
            raise ValueError("Inference cycle weeks or equity observation dates are misaligned")
        prices = row["adjusted_closes"]
        if set(prices) != set(TICKERS) or not all(positive(price) for price in prices.values()):
            raise ValueError(f"Incomplete stock prices for {week}")
        if row["tpi"] is not None and not positive(row["tpi"]):
            raise ValueError(f"Invalid token price for {week}")
        if row["rankings_tokens"] is not None:
            if token_integer(row["rankings_tokens"]) <= 0:
                raise ValueError(f"Invalid rankings usage for {week}")
            has_rankings = True
        paid = row["paid_sample"]
        if paid is not None and (set(paid) != {"effective_price", "tokens_index", "spend_index"}
                                 or not all(positive(value) for value in paid.values())):
            raise ValueError(f"Invalid historical paid sample for {week}")
    baseline = publication["weeks"][0]
    if not positive(baseline["tpi"]) or baseline["paid_sample"] is None:
        raise ValueError("Missing inference cycle baseline")
    stamp = publication["rankings_as_of"]
    if has_rankings != (stamp is not None):
        raise ValueError("Rankings usage and its source timestamp must be published together")
    if stamp is not None:
        timestamp(stamp)
    return publication


def get_json(url, params, headers=None):
    import requests

    try:
        response = requests.get(url, params=params, headers=headers, timeout=30, allow_redirects=False)
        if response.status_code != 200:
            raise ValueError(f"HTTP {response.status_code}")
        return response.json()
    except requests.RequestException as exc:
        raise ValueError(f"Request failed ({type(exc).__name__})") from None


def price_history():
    rows = get_json(TPI_URL, {"sort": "-week_ending", "limit": 100, "fields": "week_ending,tpi_value"})
    if not isinstance(rows, list) or not rows:
        raise ValueError("Empty token price history")
    prices = {}
    for row in rows:
        friday = parse_date(row["week_ending"])
        if friday < FIRST_WEEK - 2 * DAY:
            continue
        week = friday + 2 * DAY
        price = row["tpi_value"]
        if friday.weekday() != 4 or week in prices or not positive(price):
            raise ValueError("Invalid Token Price Index snapshot")
        prices[week] = price
    if not prices:
        raise ValueError("No weekly token price snapshots")
    return prices


def rankings_weeks(payload, start, end):
    meta = payload["meta"]
    stamp = meta["as_of"]
    timestamp(stamp)
    available = parse_date(meta["end_date"])
    if parse_date(meta["start_date"]) != start or available > end:
        raise ValueError("Unexpected OpenRouter date window")
    daily = defaultdict(dict)
    for row in payload["data"]:
        day = parse_date(row["date"])
        model = row["model_permaslug"]
        if not start <= day <= available or not isinstance(model, str) or not model or model in daily[day]:
            raise ValueError("Unexpected or duplicate OpenRouter observation")
        daily[day][model] = token_integer(row["total_tokens"])
    totals = {}
    for week in dates(start + 6 * DAY, available, WEEK):
        week_days = [daily.get(day) for day in dates(week - 6 * DAY, week)]
        if all(week_days):
            total = sum(sum(models.values()) for models in week_days)
            if total:
                totals[week] = str(total)
    return totals, stamp


def rankings_history(start_week, end_week, key):
    totals = {}
    stamp = None
    for start in dates(start_week - 6 * DAY, end_week, 4 * WEEK):
        end = min(end_week, start + 27 * DAY)
        payload = get_json(RANKINGS_URL, {"start_date": start.isoformat(), "end_date": end.isoformat(),
                                       "period": "day"}, {"Authorization": f"Bearer {key}"})
        batch, as_of = rankings_weeks(payload, start, end)
        if batch:
            totals.update(batch)
            if stamp is None or timestamp(as_of) > timestamp(stamp):
                stamp = as_of
    return totals, stamp


def equity_history(last_week):
    from pipeline.fetchers import yahoo_history

    start = FIRST_WEEK - 6 * DAY
    closes = yahoo_history(TICKERS, start=start.isoformat(), end=(last_week + DAY).isoformat())
    by_week = {}
    # Take a single common session, including weeks whose Friday was a market holiday.
    for idx, row in closes.sort_index().iterrows():
        session = idx.date()
        if start <= session <= last_week and session.weekday() < 5:
            week = session + (6 - session.weekday()) * DAY
            by_week[week] = (session.isoformat(), {symbol: float(row[symbol]) for symbol in TICKERS})
    return by_week


def refresh(prior, now, key):
    last_week = now.date() - (now.weekday() + 1) * DAY
    previous = {parse_date(row["week_end"]): row for row in prior["weeks"]}
    if last_week < max(previous):
        raise ValueError("Refresh would remove published weeks")
    equities = equity_history(last_week)
    stamp = prior["rankings_as_of"]
    try:
        prices = price_history()
    except (KeyError, TypeError, ValueError) as exc:
        log.warning("Token Price Index refresh failed: %s. Keeping dated prices.", exc)
        prices = {}
    volumes = {}
    if key:
        # Backfill the first missing week, or recheck the latest complete week for revisions.
        start = next((week for week in dates(FIRST_WEEK, last_week, WEEK)
                      if not previous.get(week, {}).get("rankings_tokens")), last_week)
        try:
            volumes, collected = rankings_history(start, last_week, key)
            if collected is not None and (stamp is None or timestamp(collected) >= timestamp(stamp)):
                stamp = collected
            else:
                volumes = {}
        except (KeyError, TypeError, ValueError) as exc:
            log.warning("OpenRouter refresh failed: %s. Keeping dated usage.", exc)
    else:
        log.warning("OPENROUTER_API_KEY is unset. Keeping dated OpenRouter usage.")

    weeks = []
    for week in dates(FIRST_WEEK, last_week, WEEK):
        if week not in equities:
            raise ValueError(f"No Yahoo Finance week ending {week}")
        equity_date, closes = equities[week]
        old = previous.get(week, {})
        weeks.append({"week_end": week.isoformat(), "equity_date": equity_date, "adjusted_closes": closes,
                      "tpi": prices.get(week, old.get("tpi")),
                      "rankings_tokens": volumes.get(week, old.get("rankings_tokens")),
                      "paid_sample": old.get("paid_sample")})
    for key, label in (("tpi", "Token Price Index"), ("rankings_tokens", "OpenRouter rankings")):
        latest = next((row["week_end"] for row in reversed(weeks) if row[key] is not None), "unavailable")
        if latest != last_week.isoformat():
            log.warning("%s coverage through %s. Latest complete week ends %s.", label, latest, last_week)
    return validate({"schema_version": 1, "rankings_as_of": stamp, "weeks": weeks})


def write(publication):
    validate(publication)
    temporary = OUTPUT.with_suffix(".tmp")
    temporary.write_text(json.dumps(publication, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    temporary.replace(OUTPUT)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--validate", action="store_true", help="validate the committed public file")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    current = validate(json.loads(OUTPUT.read_text(encoding="utf-8")))
    if not args.validate:
        current = refresh(current, datetime.now(timezone.utc), os.getenv("OPENROUTER_API_KEY", "").strip())
        write(current)
    print(f"AI Inference Cycle validated through {current['weeks'][-1]['week_end']} with seven stocks and SPY")


if __name__ == "__main__":
    main()
