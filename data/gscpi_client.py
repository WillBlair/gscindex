"""
NY Fed Global Supply Chain Pressure Index (GSCPI)
==================================================
GSCPI is not on FRED; we load the official vintage matrix CSV published by
the New York Fed and extract the latest estimate for each calendar month.
"""

from __future__ import annotations

import io
import logging
from datetime import datetime

import pandas as pd
import requests

from data.cache import get_cached, set_cached

logger = logging.getLogger(__name__)

_GSCPI_CSV_URL = (
    "https://www.newyorkfed.org/medialibrary/research/interactives/"
    "data/gscpi/gscpi_interactive_data.csv"
)
_CACHE_KEY = "nyfed_gscpi_monthly_v3"
_CACHE_TTL = 6 * 3600  # 6 hours — index updates monthly

# Excel serial day 0 (one NY Fed export used Excel serial dates such as 44562 = 2022-01-01
# as column headers).
_EXCEL_EPOCH = pd.Timestamp("1899-12-30")

# Every date format the NY Fed file has used. Only these exact formats are accepted, so a
# new layout fails the parse (and the category falls back) and is never guessed at.
# Vintage column headers: "Jan-22", then Excel serials, then "1/1/2022" (from December 2026).
_VINTAGE_FORMATS = ("%b-%y", "%m/%d/%Y")
# Row labels (the data month): "30-Sep-1997", then "30-Sep-97" (from December 2026).
_ROW_DATE_FORMATS = ("%d-%b-%Y", "%d-%b-%y")
_EARLIEST_MONTH = pd.Timestamp("1995-01-01")


def _parse_date(text: str, formats: tuple[str, ...]) -> pd.Timestamp | None:
    """The first of ``formats`` that matches ``text`` exactly, or None."""
    for fmt in formats:
        try:
            return pd.Timestamp(datetime.strptime(text, fmt))
        except ValueError:
            continue
    return None


def _month_end(parsed: pd.Timestamp | None) -> pd.Timestamp | None:
    """Month end of a parsed date, or None when it is outside the series' possible range."""
    if parsed is None or pd.isna(parsed):
        return None
    month_end = (parsed + pd.offsets.MonthEnd(0)).normalize()
    # GSCPI starts in 1997 and can't be dated beyond next year. Anything else is a mis-parse.
    if not (_EARLIEST_MONTH <= month_end <= pd.Timestamp.now() + pd.DateOffset(years=1)):
        return None
    return month_end


def _parse_month_column(col: str) -> pd.Timestamp | None:
    """Parse a vintage column header to a month-end Timestamp.

    Supports the header formats the NY Fed has used: "Jan-22", "1/1/2022" and Excel serial
    dates ("44562"). Returns None for anything else (parsing must not crash on format drift).
    """
    text = str(col).strip()
    parsed = _parse_date(text, _VINTAGE_FORMATS)
    if parsed is None:
        try:
            parsed = _EXCEL_EPOCH + pd.Timedelta(days=float(text))
        except (ValueError, OverflowError):
            return None
    return _month_end(parsed)


def _parse_row_month(label: object) -> pd.Timestamp | None:
    """Parse a row label (the data month, e.g. "30-Nov-26") to a month-end Timestamp."""
    return _month_end(_parse_date(str(label).strip(), _ROW_DATE_FORMATS))


# Stale-cache fallback TTL: if the download fails (network error, HTTP error), reuse the
# last good GSCPI for up to 60 days. GSCPI moves monthly, so a slightly stale real reading
# is right for a blip. A file that downloads but cannot be read is different: it raises,
# so the category shows as a flagged fallback at once (see _parse_gscpi_csv).
_STALE_FALLBACK_TTL = 60 * 86400


def _series_from_cache(cached: dict) -> pd.Series:
    """Rebuild the GSCPI Series from a cached payload."""
    series = pd.Series(cached["values"], name="GSCPI")
    series.index = pd.DatetimeIndex(cached["dates"])
    return series.sort_index()


def _parse_gscpi_csv(content: bytes) -> pd.Series:
    """Monthly GSCPI by data month end from the NY Fed file. Raises when nothing can be read.

    The CSV is a vintage matrix: each row is a data month ("Date"), each column is a release
    (vintage). A vintage's last value is the PREVIOUS month's reading, so values are keyed by
    the row's data month, taking the newest vintage that has a value for it.
    """
    df = pd.read_csv(io.BytesIO(content), encoding="utf-8-sig", na_values=["#N/A"])
    df.columns = ["Date"] + list(df.columns[1:])
    vintage_cols = [c for c in df.columns[1:] if _parse_month_column(c) is not None]
    skipped = [c for c in df.columns[1:] if c not in vintage_cols]
    if skipped:
        logger.warning("GSCPI: skipping unparseable vintage columns %r", skipped)
    vintage_cols.sort(key=_parse_month_column)
    values = df[vintage_cols].apply(pd.to_numeric, errors="coerce")
    latest = values.ffill(axis=1).iloc[:, -1] if vintage_cols else pd.Series(dtype=float)
    months = [_parse_row_month(label) for label in df["Date"]]
    unread = [str(label) for label, month in zip(df["Date"], months) if month is None and not pd.isna(label)]
    if unread:
        logger.warning("GSCPI: skipping %d rows with unparseable dates, e.g. %r", len(unread), unread[:3])

    by_month: dict[pd.Timestamp, float] = {}
    for month, value in zip(months, latest):
        if month is None or pd.isna(value):
            continue
        by_month[month] = float(value)
    if not by_month:
        raise ValueError("GSCPI CSV parsed empty — NY Fed format may have changed")
    return pd.Series(by_month, name="GSCPI").sort_index()


def fetch_gscpi_series() -> pd.Series:
    """Return monthly GSCPI levels (z-score; higher = more pressure)."""
    cached = get_cached(_CACHE_KEY, ttl=_CACHE_TTL)
    if cached is not None:
        return _series_from_cache(cached)

    try:
        resp = requests.get(_GSCPI_CSV_URL, timeout=30)
        resp.raise_for_status()
    except requests.RequestException as exc:
        # The download failed: reuse the last good reading (up to 60 days old).
        stale = get_cached(_CACHE_KEY, ttl=_STALE_FALLBACK_TTL)
        if stale is not None:
            logger.warning("GSCPI live fetch failed (%s); serving stale cached series", exc)
            return _series_from_cache(stale)
        raise

    # A file that arrives but cannot be read (a new layout, an error page) must raise and is
    # never answered from the stale copy: in December 2026 that copy hid a changed layout
    # for a week while a newer month went unread.
    series = _parse_gscpi_csv(resp.content)
    set_cached(
        _CACHE_KEY,
        {
            "dates": [d.strftime("%Y-%m-%d") for d in series.index],
            "values": series.tolist(),
        },
    )
    logger.info("Fetched GSCPI: %d monthly points, latest=%.2f", len(series), series.iloc[-1])
    return series


def latest_published_gscpi(series: pd.Series) -> tuple[float, pd.Timestamp]:
    """Return the newest month that should be treated as published (lag 1 month)."""
    if series.empty:
        raise ValueError("GSCPI series is empty")
    now = pd.Timestamp(datetime.now().date())
    prev_month_end = (now.replace(day=1) - pd.Timedelta(days=1)).normalize()
    eligible = series[series.index <= prev_month_end]
    if eligible.empty:
        eligible = series
    date = eligible.index[-1]
    return float(eligible.iloc[-1]), date
