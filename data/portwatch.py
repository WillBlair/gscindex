"""
IMF PortWatch chokepoint traffic
================================
Daily vessel transit counts through the world's main maritime chokepoints,
from IMF PortWatch (satellite AIS ship tracking; free, public, no key).
https://portwatch.imf.org

For each chokepoint we compare the average daily transits over the latest
7 days of data with "normal": the average for the same calendar month in
2022 and 2023, before the Red Sea attacks rerouted shipping. PortWatch
publishes with a lag of a few days, so the result carries its own as-of
date.

The service has a per-minute quota that other clients can use up, so any request may be
refused (error 429). Good data is saved and topped up with the newest days; after a failure
the saved copy is served and PortWatch is left alone for a while. The aggregator also keeps the
saved copies in the database (``export_saved`` / ``restore_saved``), because a deploy wipes the disk.
"""
from __future__ import annotations

import logging
import time
from datetime import date, timedelta

import numpy as np
import pandas as pd
import requests

import config
from data.cache import get_cache_age_seconds, get_cached, set_cached

logger = logging.getLogger(__name__)

_URL = (
    "https://services9.arcgis.com/weJ1QsnbMYJlCHdG/arcgis/rest/services/"
    "Daily_Chokepoints_Data/FeatureServer/0/query"
)
_TIMEOUT = 20
_CACHE_KEY = "portwatch_chokepoints_v1"
_CACHE_TTL = 6 * 3600
_STALE_TTL = 3 * 86400
RECENT_DAYS = 7
BASELINE_YEARS = (2022, 2023)

# Category scoring (Chokepoints provider). Short names -> PortWatch portids; the Dover
# and Bosporus ids come from the PortWatch_chokepoints_database layer.
PORTIDS: dict[str, str] = {
    "Hormuz": "chokepoint6",
    "BabM": "chokepoint4",
    "Suez": "chokepoint1",
    "Panama": "chokepoint2",
    "Malacca": "chokepoint5",
    "Taiwan": "chokepoint11",
    "Gibraltar": "chokepoint8",
    "Dover": "chokepoint9",
    "Bosporus": "chokepoint3",
    "Cape": "chokepoint7",
}
# The eight scored corridors. RedSea is the worse of Bab el-Mandeb and Suez; Cape of
# Good Hope is context only (it rises when ships reroute).
CORRIDORS = ["Malacca", "Taiwan", "Gibraltar", "Hormuz", "Dover", "RedSea", "Bosporus", "Panama"]
RATIO_COLUMNS = CORRIDORS + ["BabM", "Suez", "Cape"]
_DAILY_KEY = "portwatch_daily_v1"
_DAILY_TTL = 6 * 3600
# How long a saved daily copy stays usable when it cannot be refreshed. The category still ages
# the data by its own as-of date, so an old copy is flagged stale and then dropped as usual.
_DAILY_SAVED_TTL = config.FRESHNESS["chokepoint_flow"][1] * 86400
_FAILED_KEY = "portwatch_failed_v1"
# The traffic pane's 2022-2023 baseline never gets new days; one copy per calendar month.
_BASELINE_KEY = "portwatch_baseline_v1"
_BASELINE_TTL = 30 * 86400
_PAGE_SIZE = 1000
_MAX_PAGES = 200

# (PortWatch id, display name) in display order.
CHOKEPOINTS: list[tuple[str, str]] = [
    ("chokepoint6", "Hormuz"),
    ("chokepoint4", "Bab el-Mandeb"),
    ("chokepoint1", "Suez"),
    ("chokepoint2", "Panama"),
    ("chokepoint5", "Malacca"),
    ("chokepoint11", "Taiwan Strait"),
    ("chokepoint8", "Gibraltar"),
    ("chokepoint7", "Cape of Good Hope"),
]


def _query(where: str, fields: str, order: str | None = None, count: int = 2000,
           offset: int = 0) -> list[dict]:
    params = {"where": where, "outFields": fields, "f": "json", "resultRecordCount": count}
    if order:
        params["orderByFields"] = order
    if offset:
        params["resultOffset"] = offset
    resp = requests.get(_URL, params=params, timeout=_TIMEOUT)
    resp.raise_for_status()
    body = resp.json()
    if "error" in body:
        raise RuntimeError(f"PortWatch error: {body['error']}")
    return [f["attributes"] for f in body.get("features", [])]


def _now() -> float:
    return time.time()


def _recently_failed() -> bool:
    return get_cached(_FAILED_KEY, ttl=config.PORTWATCH_FAILURE_RETRY_SECONDS) is not None


def _mark_failed(exc: Exception) -> None:
    """Record a failure on disk; a failed write is logged, never raised."""
    try:
        set_cached(_FAILED_KEY, {"error": f"{type(exc).__name__}: {exc}"[:300]})
    except Exception as write_exc:
        logger.warning("PortWatch failure marker not written: %s", write_exc)


def export_saved() -> dict:
    """The saved copies on disk as ``{cache key: {"saved_at": epoch seconds, "data": ...}}``."""
    out = {}
    for key, ttl in ((_DAILY_KEY, _DAILY_SAVED_TTL), (_CACHE_KEY, _STALE_TTL)):
        data, age = get_cached(key, ttl=ttl), get_cache_age_seconds(key)
        if data and age is not None:
            out[key] = {"saved_at": round(time.time() - age), "data": data}
    return out


def has_saved_daily() -> bool:
    return get_cached(_DAILY_KEY, ttl=_DAILY_SAVED_TTL) is not None


def restore_saved(copies: dict | None) -> list[str]:
    """Put exported copies back on disk where there is none, at their real age; returns the keys."""
    restored = []
    for key, ttl in ((_DAILY_KEY, _DAILY_SAVED_TTL), (_CACHE_KEY, _STALE_TTL)):
        copy = copies.get(key) if isinstance(copies, dict) else None
        if not isinstance(copy, dict) or not isinstance(copy.get("data"), dict):
            continue
        saved_at = copy.get("saved_at")
        if not isinstance(saved_at, (int, float)) or get_cached(key, ttl=ttl) is not None:
            continue
        set_cached(key, copy["data"], age_seconds=max(0.0, time.time() - saved_at))
        restored.append(key)
    return restored


def _ids_clause() -> str:
    return "portid IN (" + ",".join(f"'{pid}'" for pid, _ in CHOKEPOINTS) + ")"


def _month_window(year: int, month: int) -> tuple[date, date]:
    start = date(year, month, 1)
    end = date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1)
    return start, end


def compute_traffic(recent_rows: list[dict], baseline_rows: list[dict], as_of: date) -> dict:
    """Pure: turn raw PortWatch rows into the panel payload."""
    recent: dict[str, list[float]] = {}
    for row in recent_rows:
        recent.setdefault(row["portid"], []).append(float(row.get("n_total") or 0))
    normal: dict[str, list[float]] = {}
    for row in baseline_rows:
        normal.setdefault(row["portid"], []).append(float(row.get("n_total") or 0))

    items = []
    for pid, name in CHOKEPOINTS:
        r, b = recent.get(pid), normal.get(pid)
        if not r or not b:
            continue
        recent_avg = sum(r) / len(r)
        normal_avg = sum(b) / len(b)
        if normal_avg <= 0:
            continue
        items.append({
            "name": name,
            "recent_per_day": round(recent_avg, 1),
            "normal_per_day": round(normal_avg, 1),
            "pct_of_normal": round(100 * recent_avg / normal_avg),
        })
    return {
        "as_of": as_of.isoformat(),
        "recent_days": RECENT_DAYS,
        "baseline": f"same month in {BASELINE_YEARS[0]}-{BASELINE_YEARS[-1]}",
        "source": "IMF PortWatch",
        "chokepoints": items,
    }


def _baseline_rows(month: int) -> list[dict]:
    """Daily rows for ``month`` in the baseline years, saved once every chokepoint is present."""
    key = f"{_BASELINE_KEY}_{month:02d}"
    cached = get_cached(key, ttl=_BASELINE_TTL)
    if cached:
        return cached
    windows = [_month_window(y, month) for y in BASELINE_YEARS]
    period = " OR ".join(f"(date >= DATE '{a}' AND date <= DATE '{b}')" for a, b in windows)
    rows = _query(f"{_ids_clause()} AND ({period})", "date,portid,n_total")
    if {pid for pid, _ in CHOKEPOINTS} <= {row.get("portid") for row in rows}:
        set_cached(key, rows)
    return rows


def fetch_chokepoint_traffic() -> dict | None:
    """Return chokepoint traffic vs normal, or None when unavailable.

    When PortWatch fails, a saved copy up to ``_STALE_TTL`` old is served, and no new request is
    made for ``PORTWATCH_FAILURE_RETRY_SECONDS``. With no saved copy every call tries again.
    """
    cached = get_cached(_CACHE_KEY, ttl=_CACHE_TTL)
    if cached:
        return cached
    saved = get_cached(_CACHE_KEY, ttl=_STALE_TTL)
    if saved and _recently_failed():
        return saved
    try:
        latest_rows = _query(_ids_clause(), "date", order="date DESC", count=1)
        if not latest_rows:
            raise RuntimeError("PortWatch returned no rows")
        as_of = date.fromisoformat(str(latest_rows[0]["date"])[:10])
        start = as_of - timedelta(days=RECENT_DAYS - 1)
        recent_rows = _query(
            f"{_ids_clause()} AND date >= DATE '{start}' AND date <= DATE '{as_of}'",
            "date,portid,n_total",
        )
        result = compute_traffic(recent_rows, _baseline_rows(as_of.month), as_of)
        if not result["chokepoints"]:
            raise RuntimeError("PortWatch rows did not match any chokepoint")
    except Exception as exc:
        logger.warning("PortWatch chokepoint fetch failed: %s", exc)
        _mark_failed(exc)
        return saved
    set_cached(_CACHE_KEY, result)
    return result


def _daily_frame(rows: list[dict]) -> pd.DataFrame:
    """Rows from the daily layer as a frame of known corridors; anything unusable is dropped."""
    cols = ["date", "portid", "n_total", "capacity"]
    if not rows:
        return pd.DataFrame(columns=cols)
    df = pd.DataFrame(rows).reindex(columns=cols)
    df = df[df["portid"].isin(PORTIDS.values())].copy()
    dates = df["date"]
    if pd.api.types.is_numeric_dtype(dates):
        df["date"] = pd.to_datetime(dates, unit="ms", errors="coerce")
    else:
        df["date"] = pd.to_datetime(dates.astype("string").str[:10], errors="coerce")
    df["n_total"] = pd.to_numeric(df["n_total"], errors="coerce")
    df["capacity"] = pd.to_numeric(df["capacity"], errors="coerce")
    return df.dropna(subset=["date"]).reset_index(drop=True)


def _saved_daily(start: date, ttl: int) -> tuple[date, float, pd.DataFrame] | None:
    """(first day, time of the last full download, frame) of a saved copy that covers ``start``."""
    cached = get_cached(_DAILY_KEY, ttl=ttl)
    if not isinstance(cached, dict) or not cached.get("rows"):
        return None
    try:
        saved_start = date.fromisoformat(cached["start"])
        full_at = float(cached.get("full_at") or 0)
        frame = _daily_frame(cached["rows"])
    except (KeyError, TypeError, ValueError):
        return None
    return (saved_start, full_at, frame) if saved_start <= start and not frame.empty else None


def _save_daily(start: date, full_at: float, df: pd.DataFrame) -> None:
    records = df.assign(date=df["date"].dt.strftime("%Y-%m-%d"))
    records = records.astype(object).where(records.notna(), None).to_dict("records")
    set_cached(_DAILY_KEY, {"start": start.isoformat(), "full_at": full_at, "rows": records})


def _download_daily(start: date) -> pd.DataFrame:
    """Every row from ``start`` on, paging the ArcGIS layer until it returns an empty page."""
    ids = ",".join(f"'{pid}'" for pid in PORTIDS.values())
    where = f"portid IN ({ids}) AND date >= DATE '{start}'"
    rows: list[dict] = []
    for _ in range(_MAX_PAGES):
        page = _query(where, "date,portid,n_total,capacity", order="ObjectId",
                      count=_PAGE_SIZE, offset=len(rows))
        if not page:
            break
        rows.extend(page)
    else:
        raise RuntimeError("PortWatch paging did not finish")
    return _daily_frame(rows)


def _refresh_from(saved: pd.DataFrame, saved_start: date) -> date:
    """First day to ask for: the overlap before the corridor that is furthest behind.

    A corridor missing from the saved copy needs the whole window again.
    """
    last = saved.dropna(subset=["n_total"]).groupby("portid")["date"].max()
    last = last.reindex(list(PORTIDS.values()))
    if last.isna().any():
        return saved_start
    return max(saved_start, last.min().date() - timedelta(days=config.PORTWATCH_OVERLAP_DAYS))


def _merge_daily(saved: pd.DataFrame, new: pd.DataFrame) -> pd.DataFrame:
    """Saved rows topped up with new ones; a new row replaces the saved one for that day."""
    merged = pd.concat([saved, new], ignore_index=True)
    merged = merged.drop_duplicates(["date", "portid"], keep="last")
    return merged.sort_values(["date", "portid"]).reset_index(drop=True)


def fetch_chokepoint_daily(start: date) -> pd.DataFrame:
    """Daily transits for every scored corridor from ``start``: date, portid, n_total, capacity.

    A saved copy that covers ``start`` is reused for ``_DAILY_TTL``, then topped up with the
    newest days, or once a day with the whole window for revisions of older days (days before
    ``start`` are let go, so the copy does not grow). If that fails, the saved copy is served and PortWatch is not asked again
    for ``PORTWATCH_FAILURE_RETRY_SECONDS``.

    Without a usable saved copy the whole window is downloaded: errors propagate, and an empty
    result is returned as an empty frame for the caller to judge.
    """
    fresh = _saved_daily(start, _DAILY_TTL)
    if fresh is not None:
        return fresh[2]

    saved = _saved_daily(start, _DAILY_SAVED_TTL)
    if saved is None:
        try:
            df = _download_daily(start)
        except Exception as exc:
            _mark_failed(exc)
            raise
        if not df.empty:
            _save_daily(start, _now(), df)
        return df

    saved_start, full_at, frame = saved
    if _recently_failed():
        return frame
    since = _refresh_from(frame, saved_start)
    if _now() - full_at >= config.PORTWATCH_FULL_REFRESH_SECONDS:
        since = start
    try:
        new = _download_daily(since).dropna(subset=["n_total"])
        if new.empty:
            raise RuntimeError("PortWatch returned no usable rows")
    except Exception as exc:
        logger.warning("PortWatch daily refresh failed, using the saved copy (data to %s): %s",
                       frame["date"].max().date(), exc)
        _mark_failed(exc)
        return frame
    merged = _merge_daily(frame, new)
    merged = merged[merged["date"] >= pd.Timestamp(start)].reset_index(drop=True)
    _save_daily(start, _now() if since <= start else full_at, merged)
    return merged


def corridor_ratios(daily: pd.DataFrame, baseline: dict) -> pd.DataFrame:
    """Daily 7-day mean transits over the same calendar month's baseline, per corridor.

    Columns are RATIO_COLUMNS. A corridor with no data, a gap inside the 7 days, or a
    missing or non-positive baseline is NaN. RedSea is the worse of BabM and Suez.
    """
    if daily is None or daily.empty:
        return pd.DataFrame(columns=RATIO_COLUMNS, dtype=float)
    names = {pid: name for name, pid in PORTIDS.items()}
    d = daily.assign(name=daily["portid"].map(names)).dropna(subset=["name"])
    d = d.drop_duplicates(["date", "name"], keep="last")
    wide = d.pivot(index="date", columns="name", values="n_total").astype(float)
    wide = wide.sort_index().asfreq("D").reindex(columns=list(PORTIDS))
    mean7 = wide.rolling(RECENT_DAYS, min_periods=RECENT_DAYS).mean()
    months = wide.index.month
    base = pd.DataFrame(index=wide.index, columns=wide.columns, dtype=float)
    for name in wide.columns:
        by_month = baseline.get(name) or {}
        vals = np.array([float(by_month.get(str(m), by_month.get(m, np.nan))) for m in range(1, 13)])
        vals[~(np.isfinite(vals) & (vals > 0))] = np.nan
        base[name] = vals[months - 1]
    ratios = mean7 / base
    ratios["RedSea"] = ratios[["BabM", "Suez"]].min(axis=1, skipna=False)
    return ratios[RATIO_COLUMNS]


def chokepoint_score(ratios_row: pd.Series, weights: dict) -> float:
    """0-100 category score from one day's ratios; NaN when any weighted corridor is NaN."""
    ratios = np.array([ratios_row.get(c, np.nan) for c in weights], dtype=float)
    if not np.isfinite(ratios).all():
        return float("nan")
    w = np.array(list(weights.values()), dtype=float)
    share = np.clip(ratios / config.CHOKEPOINT_DEADBAND, 0.0, 1.0)
    score = 100.0 - 100.0 * config.CHOKEPOINT_SEVERITY * float(np.sum(w * (1.0 - share)))
    return float(np.clip(score, 0.0, 100.0))
