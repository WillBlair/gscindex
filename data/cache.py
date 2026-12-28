"""
Simple File-Based Cache
========================
Prevents hammering APIs on every page load during development.

Cached data is stored as JSON files in ``data/.cache/`` with a configurable
TTL (time-to-live). The cache directory is git-ignored.

Usage
-----
>>> from data.cache import get_cached, set_cached
>>> result = get_cached("fred_DCOILWTICO")
>>> if result is None:
...     result = expensive_api_call()
...     set_cached("fred_DCOILWTICO", result)
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from pathlib import Path
import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

_CACHE_DIR = Path(__file__).parent / ".cache"

# Default TTL: 1 hour. Override per call if needed.
DEFAULT_TTL_SECONDS = 3600

# Versioned snapshot key — bump when the snapshot schema changes so old
# cached payloads are never deserialized into new code.
_DASHBOARD_SNAPSHOT_KEY = "dashboard_snapshot_safe_v2"


def _get_cache_path(key: str, ext: str = ".json") -> Path:
    """Return cache path for a key and extension."""
    _CACHE_DIR.mkdir(parents=True, exist_ok=True)
    return _CACHE_DIR / f"{key}{ext}"


def _write_text_atomic(path: Path, content: str, mtime: float | None = None) -> None:
    """Atomically write text file to avoid torn writes. ``mtime`` backdates the file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as tmp:
        tmp.write(content)
        tmp.flush()
        os.fsync(tmp.fileno())
        temp_name = tmp.name
    if mtime is not None:
        os.utime(temp_name, (mtime, mtime))
    os.replace(temp_name, path)



def get_cached(key: str, ttl: int = DEFAULT_TTL_SECONDS) -> dict | list | None:
    """Return cached data if it exists and hasn't expired.

    Parameters
    ----------
    key : str
        Cache key (used as filename, so keep it filesystem-safe).
    ttl : int
        Maximum age in seconds before the cache is considered stale.

    Returns
    -------
    dict | list | None
        The cached data, or ``None`` if cache is missing or expired.
    """
    path = _get_cache_path(key, ext=".json")
    if not path.exists():
        return None

    age_seconds = time.time() - path.stat().st_mtime
    if age_seconds > ttl:
        return None

    try:
        return json.loads(path.read_text())
    except Exception as e:
        logger.warning("Cache read failed for %s: %s", key, e)
        return None


def get_cache_age_seconds(key: str, ext: str = ".json") -> float | None:
    """Return cache file age in seconds, or None if the entry does not exist."""
    path = _get_cache_path(key, ext=ext)
    if not path.exists():
        return None
    return time.time() - path.stat().st_mtime


def set_cached(key: str, data: dict | list, age_seconds: float = 0.0) -> None:
    """Write data to the cache.

    Parameters
    ----------
    key : str
        Cache key.
    data : dict | list
        JSON-serializable data to store.
    age_seconds : float
        How old the data already is (a copy restored from elsewhere), counted by every TTL.
    """
    path = _get_cache_path(key, ext=".json")
    mtime = time.time() - age_seconds if age_seconds > 0 else None
    _write_text_atomic(path, json.dumps(data, default=str), mtime)



def clear_cache() -> None:
    """Delete all cached files. Useful for forcing a full refresh."""
    if _CACHE_DIR.exists():
        for f in _CACHE_DIR.glob("*"):
            f.unlink()

def set_cached_dashboard(data: dict) -> None:
    """Save the full dashboard state as JSON (safe serialization).

    Converts complex types (Pandas Series/Index) to standard lists/strings
    to avoid pickle dependency issues on production servers.
    """
    set_cached(_DASHBOARD_SNAPSHOT_KEY, dashboard_to_safe_dict(data))


def dashboard_to_safe_dict(data: dict) -> dict:
    """JSON-safe copy of a dashboard snapshot (no Pandas types)."""
    safe_data = data.copy()
    
    # 1. Convert Index to list of strings
    if "dates" in safe_data and isinstance(safe_data["dates"], pd.Index):
        safe_data["dates"] = safe_data["dates"].strftime("%Y-%m-%d").tolist()
        
    # 2. Convert DataFrames/Series to primitive dictionaires/lists
    if "category_history" in safe_data:
        # Convert {cat: Series} -> {cat: list[float]}
        safe_history = {}
        for cat, series in safe_data["category_history"].items():
            if isinstance(series, pd.Series):
                safe_history[cat] = series.replace({np.nan: None}).tolist()
            else:
                safe_history[cat] = series
        safe_data["category_history"] = safe_history

    return safe_data


def reconstruct_dashboard_state(data: dict) -> dict:
    """Helper to reconstruct Pandas types from JSON-safe dashboard state."""
    try:
        if "dates" in data and data["dates"]:
             data["dates"] = pd.to_datetime(data["dates"])
            
        if "category_history" in data and "dates" in data:
            restored_history = {}
            for cat, values in data["category_history"].items():
                # Reconstruct Series using the datetime index
                restored_history[cat] = pd.Series(values, index=data["dates"], name=cat)
            data["category_history"] = restored_history
        return data
    except Exception as e:
        logger.error(f"Failed to reconstruct dashboard state: {e}")
        return data  # Return partial/best-effort data if reconstruction fails


def get_cached_dashboard() -> dict | None:
    """Load the full dashboard state from disk cache.

    Uses a 24-hour TTL (not the default 1-hour) because stale-but-real data
    is always better than the ancient committed fallback snapshot.  On hosts
    like Render where the service spins down after 15 min of inactivity, the
    1-hour TTL was expiring before any visitor returned, forcing a fallback
    to the days-old committed snapshot every single time.

    Returns the reconstructed dashboard dict (with Pandas types restored),
    or ``None`` if there is no cached snapshot or it has expired.
    """
    data = get_cached(_DASHBOARD_SNAPSHOT_KEY, ttl=86400)
    if not data:
        return None
    return reconstruct_dashboard_state(data)
