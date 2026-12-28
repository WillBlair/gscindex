"""
Database Module
===============
Handles connections to PostgreSQL (for production) or SQLite (for local fallback).

Tables:
    subscribers           — newsletter emails
    daily_scores          — one composite score per calendar day
    daily_category_scores — one score per category per calendar day
                            (the real measurement history behind trend charts)
    disruption_events     — the Claude disruption register (data/register.py)
    gauge_readings        — daily river gauge values stored for later study (Kaub, never scored)
    source_copies         — last good download of a source that often refuses requests (PortWatch)
"""

import math
import os
import logging
import threading
from datetime import date, datetime, timedelta, timezone

logger = logging.getLogger(__name__)

# In-memory cache to avoid hammering Neon on every page load / background cycle.
# previous_score is fetched once per calendar day; daily scores are written at
# most once per hour (upsert, so the stored row converges to the day's last value).
_score_cache_lock = threading.Lock()
_cached_previous_score: float | None = None
_cached_previous_date: date | None = None       # The date we fetched it for
_daily_scores_written_hour: datetime | None = None  # Hour of the last daily-score write

# Path for local SQLite fallback (development only).
SQLITE_PATH = os.path.join(os.path.dirname(__file__), "subscribers.db")


def _resolve_db_config() -> tuple[str, str | None]:
    """Determine the database backend to use.

    Evaluated lazily at *connection time* — not at import time — so that
    environment variables loaded after this module is first imported (e.g.
    via ``dotenv.load_dotenv()`` in a cron script) are respected.
    """
    url = os.environ.get("DATABASE_URL")
    if url:
        try:
            import psycopg2  # noqa: F401 – import validates availability
            return "postgres", url
        except ImportError:
            logger.error(
                "psycopg2-binary is required for PostgreSQL connections. "
                "Falling back to SQLite."
            )
            return "sqlite", None
    return "sqlite", None


def get_db_type() -> str:
    """Return the current database backend type ('postgres' or 'sqlite')."""
    db_type, _ = _resolve_db_config()
    return db_type



def __getattr__(name: str):
    """Module-level __getattr__ so ``from data.database import DB_TYPE``
    resolves lazily instead of being pinned at import time."""
    if name == "DB_TYPE":
        return get_db_type()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def get_connection():
    db_type, url = _resolve_db_config()
    if db_type == "postgres":
        import psycopg2
        import time
        # Timeout prevents Neon serverless cold starts from blocking Gunicorn
        # threads indefinitely, but we retry to allow for cold starts.
        for attempt in range(3):
            try:
                return psycopg2.connect(url, connect_timeout=10)
            except psycopg2.OperationalError as e:
                if attempt == 2:
                    raise
                logger.warning(f"Database connection timeout, retrying... ({e})")
                time.sleep(2)
    elif db_type == "sqlite":
        import sqlite3
        # check_same_thread=False is needed because Dash runs in threads
        return sqlite3.connect(SQLITE_PATH, check_same_thread=False)
    return None

def init_db():
    conn = get_connection()
    if not conn:
        logger.warning("No database configured. Cannot initialize.")
        return
        
    db_type = get_db_type()
    try:
        with conn:
            cursor = conn.cursor()
            if db_type == "postgres":
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS subscribers (
                        id SERIAL PRIMARY KEY,
                        email VARCHAR(255) UNIQUE NOT NULL,
                        subscribed_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
                        is_active BOOLEAN DEFAULT TRUE
                    )
                """)
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS daily_scores (
                        date DATE PRIMARY KEY,
                        score REAL NOT NULL
                    )
                """)
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS daily_category_scores (
                        date DATE NOT NULL,
                        category VARCHAR(64) NOT NULL,
                        score REAL NOT NULL,
                        PRIMARY KEY (date, category)
                    )
                """)
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS dashboard_snapshot (
                        id INTEGER PRIMARY KEY,
                        payload TEXT NOT NULL,
                        updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
                    )
                """)
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS newsletter_sends (
                        send_date DATE NOT NULL,
                        email VARCHAR(255) NOT NULL,
                        sent_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
                        PRIMARY KEY (send_date, email)
                    )
                """)
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS newsletter_stories (
                        send_date DATE NOT NULL,
                        position INTEGER NOT NULL,
                        headline TEXT NOT NULL,
                        summary TEXT NOT NULL,
                        source TEXT,
                        url TEXT,
                        PRIMARY KEY (send_date, position)
                    )
                """)
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS disruption_events (
                        id TEXT PRIMARY KEY,
                        title TEXT,
                        region TEXT,
                        corridors TEXT,
                        severity REAL,
                        trade_share_pct REAL,
                        trade_share_basis TEXT,
                        opened DATE,
                        updated DATE,
                        closed DATE NULL,
                        evidence TEXT,
                        rationale TEXT
                    )
                """)
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS gauge_readings (
                        date DATE NOT NULL,
                        gauge VARCHAR(64) NOT NULL,
                        value REAL NOT NULL,
                        PRIMARY KEY (date, gauge)
                    )
                """)
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS source_copies (
                        name VARCHAR(64) PRIMARY KEY,
                        payload TEXT NOT NULL,
                        updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
                    )
                """)
                cursor.execute(
                    "ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS unsubscribed_at "
                    "TIMESTAMP WITH TIME ZONE"
                )
                cursor.execute("ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS source VARCHAR(64)")
            elif db_type == "sqlite":
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS subscribers (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        email TEXT UNIQUE NOT NULL,
                        subscribed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        is_active BOOLEAN DEFAULT 1
                    )
                """)
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS daily_scores (
                        date DATE PRIMARY KEY,
                        score REAL NOT NULL
                    )
                """)
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS daily_category_scores (
                        date DATE NOT NULL,
                        category TEXT NOT NULL,
                        score REAL NOT NULL,
                        PRIMARY KEY (date, category)
                    )
                """)
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS dashboard_snapshot (
                        id INTEGER PRIMARY KEY,
                        payload TEXT NOT NULL,
                        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    )
                """)
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS newsletter_sends (
                        send_date DATE NOT NULL,
                        email TEXT NOT NULL,
                        sent_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        PRIMARY KEY (send_date, email)
                    )
                """)
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS newsletter_stories (
                        send_date DATE NOT NULL,
                        position INTEGER NOT NULL,
                        headline TEXT NOT NULL,
                        summary TEXT NOT NULL,
                        source TEXT,
                        url TEXT,
                        PRIMARY KEY (send_date, position)
                    )
                """)
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS disruption_events (
                        id TEXT PRIMARY KEY,
                        title TEXT,
                        region TEXT,
                        corridors TEXT,
                        severity REAL,
                        trade_share_pct REAL,
                        trade_share_basis TEXT,
                        opened DATE,
                        updated DATE,
                        closed DATE NULL,
                        evidence TEXT,
                        rationale TEXT
                    )
                """)
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS gauge_readings (
                        date DATE NOT NULL,
                        gauge TEXT NOT NULL,
                        value REAL NOT NULL,
                        PRIMARY KEY (date, gauge)
                    )
                """)
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS source_copies (
                        name TEXT PRIMARY KEY,
                        payload TEXT NOT NULL,
                        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    )
                """)
                columns = {row[1] for row in cursor.execute("PRAGMA table_info(subscribers)")}
                if "unsubscribed_at" not in columns:
                    cursor.execute("ALTER TABLE subscribers ADD COLUMN unsubscribed_at TIMESTAMP")
                if "source" not in columns:
                    cursor.execute("ALTER TABLE subscribers ADD COLUMN source TEXT")
        logger.info("Database initialized (%s).", db_type)
    except Exception as e:
        logger.error(f"Failed to initialize database: {e}")
    finally:
        conn.close()

_OPTED_OUT_RESULT = {
    "success": False,
    "message": "This address unsubscribed earlier, so it can't be re-added from the form. "
               "Reply to any past briefing to resubscribe.",
}


def add_subscriber(email: str, source: str | None = None) -> dict:
    """Add an address. ``source`` is where the visitor came from (the ad link's utm tags),
    stored once on the first signup so ad spend can be compared with signups."""
    conn = get_connection()
    if not conn:
        return {"success": False, "message": "Database not configured."}

    db_type = get_db_type()
    try:
        with conn:
            cursor = conn.cursor()
            if db_type == "postgres":
                # Anyone can type any address into the form, so an address
                # that unsubscribed is never silently reactivated.
                cursor.execute(
                    "SELECT unsubscribed_at FROM subscribers WHERE email = %s", (email,)
                )
                row = cursor.fetchone()
                if row and row[0] is not None:
                    return _OPTED_OUT_RESULT
                cursor.execute("""
                    INSERT INTO subscribers (email, is_active, source)
                    VALUES (%s, TRUE, %s)
                    ON CONFLICT (email) DO NOTHING
                """, (email, source))
            elif db_type == "sqlite":
                cursor.execute(
                    "SELECT unsubscribed_at FROM subscribers WHERE email = ?", (email,)
                )
                row = cursor.fetchone()
                if row and row[0] is not None:
                    return _OPTED_OUT_RESULT
                cursor.execute("""
                    INSERT INTO subscribers (email, is_active, source)
                    VALUES (?, 1, ?)
                    ON CONFLICT(email) DO NOTHING
                """, (email, source))
        return {"success": True, "message": "Successfully subscribed!"}
    except Exception as e:
        logger.error(f"Failed to add subscriber: {e}")
        return {"success": False, "message": "An error occurred while subscribing."}
    finally:
        conn.close()

def get_active_subscribers() -> list[str]:
    conn = get_connection()
    if not conn:
        logger.warning("get_active_subscribers: no database connection available.")
        return []

    db_type = get_db_type()
    try:
        cursor = conn.cursor()
        if db_type == "postgres":
            cursor.execute("SELECT email FROM subscribers WHERE is_active = TRUE")
        elif db_type == "sqlite":
            cursor.execute("SELECT email FROM subscribers WHERE is_active = 1")

        rows = cursor.fetchall()
        emails = [row[0] for row in rows]
        logger.info(
            "Fetched %d active subscriber(s) from %s database.",
            len(emails),
            db_type,
        )
        return emails
    except Exception as e:
        logger.error(f"Failed to fetch subscribers: {e}")
        return []
    finally:
        conn.close()

def unsubscribe_user(email: str) -> bool:
    conn = get_connection()
    if not conn:
        return False

    db_type = get_db_type()
    try:
        with conn:
            cursor = conn.cursor()
            if db_type == "postgres":
                cursor.execute(
                    "UPDATE subscribers SET is_active = FALSE, "
                    "unsubscribed_at = COALESCE(unsubscribed_at, CURRENT_TIMESTAMP) WHERE email = %s",
                    (email,),
                )
            elif db_type == "sqlite":
                cursor.execute(
                    "UPDATE subscribers SET is_active = 0, "
                    "unsubscribed_at = COALESCE(unsubscribed_at, CURRENT_TIMESTAMP) WHERE email = ?",
                    (email,),
                )
        return True
    except Exception as e:
        logger.error(f"Failed to unsubscribe: {e}")
        return False
    finally:
        conn.close()

def record_daily_scores(composite: float | None, category_scores: dict[str, float]) -> bool:
    """Upsert today's composite and per-category scores.

    ``composite`` is None when a weighted category was excluded: the category rows are
    still written, but ``daily_scores`` keeps a gap for the day instead of a partial index.
    Writes at most once per hour (the 5-minute background cycle would
    otherwise burn Neon compute). Upserts mean the stored row converges
    to the day's last reading rather than freezing the first one.
    """
    global _daily_scores_written_hour

    now_hour = datetime.now().replace(minute=0, second=0, microsecond=0)
    with _score_cache_lock:
        if _daily_scores_written_hour == now_hour:
            return True  # Already persisted this hour

    conn = get_connection()
    if not conn:
        return False

    db_type = get_db_type()
    try:
        with conn:
            cursor = conn.cursor()
            if db_type == "postgres":
                if composite is not None:
                    cursor.execute("""
                        INSERT INTO daily_scores (date, score)
                        VALUES (CURRENT_DATE, %s)
                        ON CONFLICT (date) DO UPDATE
                        SET score = EXCLUDED.score
                    """, (composite,))
                for category, score in category_scores.items():
                    cursor.execute("""
                        INSERT INTO daily_category_scores (date, category, score)
                        VALUES (CURRENT_DATE, %s, %s)
                        ON CONFLICT (date, category) DO UPDATE
                        SET score = EXCLUDED.score
                    """, (category, float(score)))
            elif db_type == "sqlite":
                if composite is not None:
                    cursor.execute("""
                        INSERT INTO daily_scores (date, score)
                        VALUES (DATE('now'), ?)
                        ON CONFLICT(date) DO UPDATE
                        SET score = excluded.score
                    """, (composite,))
                for category, score in category_scores.items():
                    cursor.execute("""
                        INSERT INTO daily_category_scores (date, category, score)
                        VALUES (DATE('now'), ?, ?)
                        ON CONFLICT(date, category) DO UPDATE
                        SET score = excluded.score
                    """, (category, float(score)))
        with _score_cache_lock:
            _daily_scores_written_hour = now_hour
        return True
    except Exception as e:
        logger.error(f"Failed to record daily scores: {e}")
        return False
    finally:
        conn.close()


def get_category_score_history(category: str, days: int):
    """Return stored daily scores for one category as a pd.Series.

    The series only covers days that were actually measured — it may be
    shorter than ``days`` (or empty) while history is still accumulating.
    Charts render the gap honestly instead of backfilling synthetic data.
    """
    import pandas as pd

    conn = get_connection()
    if not conn:
        return pd.Series(dtype=float, name=category)

    db_type = get_db_type()
    try:
        cursor = conn.cursor()
        if db_type == "postgres":
            cursor.execute("""
                SELECT date, score FROM daily_category_scores
                WHERE category = %s AND date >= CURRENT_DATE - %s
                ORDER BY date ASC
            """, (category, days))
        elif db_type == "sqlite":
            cursor.execute("""
                SELECT date, score FROM daily_category_scores
                WHERE category = ? AND date >= DATE('now', ?)
                ORDER BY date ASC
            """, (category, f"-{days} days"))

        rows = cursor.fetchall()
        if not rows:
            return pd.Series(dtype=float, name=category)
        index = pd.DatetimeIndex([pd.Timestamp(r[0]) for r in rows])
        return pd.Series([float(r[1]) for r in rows], index=index, name=category)
    except Exception as e:
        logger.error(f"Failed to fetch category score history for {category}: {e}")
        return pd.Series(dtype=float, name=category)
    finally:
        conn.close()

def get_last_category_score(category: str) -> tuple[date, float] | None:
    """Newest stored ``(date, score)`` for one category, or None.

    None means no database is configured, the category has no rows, or the read failed.
    """
    conn = get_connection()
    if not conn:
        return None

    db_type = get_db_type()
    try:
        cursor = conn.cursor()
        if db_type == "postgres":
            cursor.execute("""
                SELECT date, score FROM daily_category_scores
                WHERE category = %s
                ORDER BY date DESC
                LIMIT 1
            """, (category,))
        elif db_type == "sqlite":
            cursor.execute("""
                SELECT date, score FROM daily_category_scores
                WHERE category = ?
                ORDER BY date DESC
                LIMIT 1
            """, (category,))
        else:
            return None

        row = cursor.fetchone()
        if not row:
            return None
        day = row[0]
        if isinstance(day, datetime):
            day = day.date()
        elif not isinstance(day, date):
            day = date.fromisoformat(str(day)[:10])
        return day, float(row[1])
    except Exception as e:
        logger.error(f"Failed to fetch last category score for {category}: {e}")
        return None
    finally:
        conn.close()


def get_previous_daily_score() -> float | None:
    """Fetch the most recent daily score strictly prior to today.

    Cached in memory for the current calendar day so that repeated page
    loads don't each open a Neon connection.
    """
    global _cached_previous_score, _cached_previous_date

    today = date.today()
    with _score_cache_lock:
        if _cached_previous_date == today:
            return _cached_previous_score

    conn = get_connection()
    if not conn:
        return None

    db_type = get_db_type()
    try:
        cursor = conn.cursor()
        if db_type == "postgres":
            cursor.execute("SELECT score FROM daily_scores WHERE date < CURRENT_DATE ORDER BY date DESC LIMIT 1")
        elif db_type == "sqlite":
            cursor.execute("SELECT score FROM daily_scores WHERE date < DATE('now') ORDER BY date DESC LIMIT 1")

        row = cursor.fetchone()
        score = float(row[0]) if row else None
        with _score_cache_lock:
            _cached_previous_score = score
            _cached_previous_date = today
        return score
    except Exception as e:
        logger.error(f"Failed to fetch previous daily score: {e}")
        return None
    finally:
        conn.close()


_snapshot_written_hour: datetime | None = None


def save_dashboard_snapshot(payload_json: str) -> bool:
    """Persist the latest good dashboard snapshot (one row, upserted).

    Render's disk is wiped on every deploy; this lets a new instance start
    from data that is at most an hour old instead of the committed file.
    Written at most once per hour to keep Neon compute low.
    """
    global _snapshot_written_hour

    now_hour = datetime.now().replace(minute=0, second=0, microsecond=0)
    with _score_cache_lock:
        if _snapshot_written_hour == now_hour:
            return True

    conn = get_connection()
    if not conn:
        return False
    db_type = get_db_type()
    try:
        with conn:
            cursor = conn.cursor()
            if db_type == "postgres":
                cursor.execute("""
                    INSERT INTO dashboard_snapshot (id, payload, updated_at)
                    VALUES (1, %s, CURRENT_TIMESTAMP)
                    ON CONFLICT (id) DO UPDATE
                    SET payload = EXCLUDED.payload, updated_at = EXCLUDED.updated_at
                """, (payload_json,))
            else:
                cursor.execute("""
                    INSERT INTO dashboard_snapshot (id, payload, updated_at)
                    VALUES (1, ?, CURRENT_TIMESTAMP)
                    ON CONFLICT(id) DO UPDATE
                    SET payload = excluded.payload, updated_at = excluded.updated_at
                """, (payload_json,))
        with _score_cache_lock:
            _snapshot_written_hour = now_hour
        return True
    except Exception as e:
        logger.error("Failed to save dashboard snapshot: %s", e)
        return False
    finally:
        conn.close()


def load_dashboard_snapshot() -> dict | None:
    """Return the last persisted dashboard snapshot (JSON-safe dict) or None."""
    import json

    conn = get_connection()
    if not conn:
        return None
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT payload FROM dashboard_snapshot WHERE id = 1")
        row = cursor.fetchone()
        return json.loads(row[0]) if row else None
    except Exception as e:
        logger.warning("Failed to load dashboard snapshot: %s", e)
        return None
    finally:
        conn.close()


def save_source_copy(name: str, payload_json: str) -> None:
    """Insert or replace the stored copy of one source's data. A failed write raises.

    Render's disk is wiped on every deploy; the copy lets a new instance start from the last
    good download. Callers limit it to the first cycle of a clock hour (Neon compute).
    """
    conn = get_connection()
    if not conn:
        return
    ph = "%s" if get_db_type() == "postgres" else "?"
    try:
        with conn:
            conn.cursor().execute(
                f"INSERT INTO source_copies (name, payload, updated_at) VALUES ({ph}, {ph}, CURRENT_TIMESTAMP) "
                "ON CONFLICT (name) DO UPDATE SET payload = EXCLUDED.payload, updated_at = EXCLUDED.updated_at",
                (name, payload_json))
    finally:
        conn.close()


def load_source_copy(name: str) -> dict | None:
    """The stored copy of one source's data, or None when there is none. A failed read raises."""
    import json

    conn = get_connection()
    if not conn:
        return None
    ph = "%s" if get_db_type() == "postgres" else "?"
    try:
        cursor = conn.cursor()
        cursor.execute(f"SELECT payload FROM source_copies WHERE name = {ph}", (name,))
        row = cursor.fetchone()
        return json.loads(row[0]) if row else None
    finally:
        conn.close()


def get_sent_today(send_date: date) -> set[str]:
    """Addresses that already received the newsletter for ``send_date``."""
    conn = get_connection()
    if not conn:
        return set()
    ph = "%s" if get_db_type() == "postgres" else "?"
    try:
        cursor = conn.cursor()
        cursor.execute(f"SELECT email FROM newsletter_sends WHERE send_date = {ph}", (send_date,))
        return {row[0] for row in cursor.fetchall()}
    except Exception as e:
        logger.warning("Failed to read newsletter sends: %s", e)
        return set()
    finally:
        conn.close()


def record_newsletter_send(send_date: date, email: str) -> None:
    """Mark one delivery so a retried run does not email the same person twice."""
    conn = get_connection()
    if not conn:
        return
    ph = "%s" if get_db_type() == "postgres" else "?"
    try:
        with conn:
            conn.cursor().execute(
                f"INSERT INTO newsletter_sends (send_date, email) VALUES ({ph}, {ph}) "
                "ON CONFLICT (send_date, email) DO NOTHING",
                (send_date, email),
            )
    except Exception as e:
        logger.warning("Failed to record newsletter send: %s", e)
    finally:
        conn.close()


def get_newsletter_stories(since: date) -> list[dict]:
    """Stories the daily email carried on or after ``since``, oldest first.

    Each is ``{"send_date", "headline", "summary", "source", "url"}``. A failed read returns
    an empty list: the email still goes out, without its memory of earlier days.
    """
    conn = get_connection()
    if not conn:
        return []
    ph = "%s" if get_db_type() == "postgres" else "?"
    try:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT send_date, headline, summary, source, url FROM newsletter_stories "
            f"WHERE send_date >= {ph} ORDER BY send_date, position",
            (since.isoformat(),),
        )
        return [
            {"send_date": _day(row[0]), "headline": row[1] or "", "summary": row[2] or "",
             "source": row[3] or "", "url": row[4] or ""}
            for row in cursor.fetchall()
        ]
    except Exception as e:
        logger.warning("Failed to read newsletter stories: %s", e)
        return []
    finally:
        conn.close()


def save_newsletter_stories(send_date: date, stories: list[dict]) -> None:
    """Remember the stories of one day's email.

    The first save for a date wins, so a retried run keeps the stories that some
    subscribers already received.
    """
    rows = [
        (send_date.isoformat(), position, str(story.get("headline") or ""),
         str(story.get("summary") or ""), str(story.get("source") or ""), str(story.get("url") or ""))
        for position, story in enumerate(stories or [], start=1)
    ]
    if not rows:
        return
    conn = get_connection()
    if not conn:
        return
    ph = "%s" if get_db_type() == "postgres" else "?"
    try:
        with conn:
            cursor = conn.cursor()
            cursor.execute(
                f"SELECT 1 FROM newsletter_stories WHERE send_date = {ph} LIMIT 1",
                (send_date.isoformat(),),
            )
            if cursor.fetchone():
                return
            cursor.executemany(
                "INSERT INTO newsletter_stories (send_date, position, headline, summary, source, url) "
                f"VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}) ON CONFLICT (send_date, position) DO NOTHING",
                rows,
            )
    except Exception as e:
        logger.warning("Failed to save newsletter stories: %s", e)
    finally:
        conn.close()


def get_daily_category_scores(days: int) -> dict:
    """Return stored daily scores for every category over the last ``days`` days.

    Shape: ``{"dates": ["YYYY-MM-DD", ...ascending], "scores": {category:
    [float | None, ...aligned to dates]}}``. The date axis runs from
    ``today - days`` through today, so days with no stored row show up as
    ``None`` instead of being skipped or backfilled. Returns the empty shape
    when no database is configured or the query fails.
    """
    empty = {"dates": [], "scores": {}}
    conn = get_connection()
    if not conn:
        return empty

    db_type = get_db_type()
    try:
        today = datetime.now(timezone.utc).date()
        start = today - timedelta(days=days)
        cursor = conn.cursor()
        if db_type == "postgres":
            cursor.execute("""
                SELECT date, category, score FROM daily_category_scores
                WHERE date >= %s
                ORDER BY date ASC
            """, (start,))
        elif db_type == "sqlite":
            cursor.execute("""
                SELECT date, category, score FROM daily_category_scores
                WHERE date >= ?
                ORDER BY date ASC
            """, (start.isoformat(),))
        else:
            return empty

        dates = [(start + timedelta(days=i)).isoformat() for i in range((today - start).days + 1)]
        index = {d: i for i, d in enumerate(dates)}
        scores: dict[str, list[float | None]] = {}
        for row_date, category, score in cursor.fetchall():
            pos = index.get(str(row_date)[:10])
            if pos is None:
                continue
            scores.setdefault(category, [None] * len(dates))[pos] = float(score)
        return {"dates": dates, "scores": scores}
    except Exception as e:
        logger.error(f"Failed to fetch daily category scores: {e}")
        return empty
    finally:
        conn.close()


def _day(value) -> date:
    """A DATE column value (a date, a datetime or an ISO string) as a date."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def export_category_rows(start: date, categories: list[str], strict: bool = False) -> list[tuple]:
    """Stored ``(date, category, score)`` rows from ``start`` on, ascending by date then category.

    The pseudo-category ``"composite"`` reads ``daily_scores``; every other name reads
    ``daily_category_scores``. Dates come back as ``date`` objects.

    By default a missing database or a failed query returns ``[]`` (the rebuild's dry run
    reads a database that may not exist yet). With ``strict=True`` both raise instead, so a
    backup built from this read can never silently be empty.
    """
    names = [c for c in dict.fromkeys(categories) if c != "composite"]
    want_composite = "composite" in categories
    conn = get_connection()
    if not conn:
        if strict:
            raise RuntimeError("no database configured; cannot export rows")
        return []

    db_type = get_db_type()
    ph = "%s" if db_type == "postgres" else "?"
    start_arg = start if db_type == "postgres" else start.isoformat()
    rows: list[tuple] = []
    try:
        cursor = conn.cursor()
        if names:
            marks = ", ".join([ph] * len(names))
            cursor.execute(
                f"SELECT date, category, score FROM daily_category_scores "
                f"WHERE date >= {ph} AND category IN ({marks})", (start_arg, *names))
            rows += [(_day(d), c, float(v)) for d, c, v in cursor.fetchall()]
        if want_composite:
            cursor.execute(f"SELECT date, score FROM daily_scores WHERE date >= {ph}", (start_arg,))
            rows += [(_day(d), "composite", float(v)) for d, v in cursor.fetchall()]
    except Exception as e:
        if strict:
            raise
        logger.error(f"Failed to export category rows: {e}")
        return []
    finally:
        conn.close()
    return sorted(rows, key=lambda r: (r[0], r[1]))


def count_existing_rows(keys: list[tuple[date, str]]) -> int:
    """How many of the ``(date, category)`` keys have a stored row (``"composite"`` is
    ``daily_scores``). Raises on any database error: it exists to verify a backup."""
    wanted = list(dict.fromkeys(keys))
    if not wanted:
        return 0
    conn = get_connection()
    if not conn:
        raise RuntimeError("no database configured; cannot count rows")
    db_type = get_db_type()
    ph = "%s" if db_type == "postgres" else "?"
    by_category: dict[str, list[date]] = {}
    for day, category in wanted:
        by_category.setdefault(category, []).append(day)
    total = 0
    try:
        cursor = conn.cursor()
        for category, days in by_category.items():
            for i in range(0, len(days), 500):
                chunk = days[i:i + 500]
                marks = ", ".join([ph] * len(chunk))
                args = [d if db_type == "postgres" else d.isoformat() for d in chunk]
                if category == "composite":
                    cursor.execute(f"SELECT COUNT(*) FROM daily_scores WHERE date IN ({marks})", args)
                else:
                    cursor.execute(
                        f"SELECT COUNT(*) FROM daily_category_scores "
                        f"WHERE category = {ph} AND date IN ({marks})", [category, *args])
                total += int(cursor.fetchone()[0])
    finally:
        conn.close()
    return total


def _finite_rows(rows, width: int) -> list[tuple]:
    """Rows whose score is a finite number, with the score as a float; others are dropped."""
    out = []
    for row in rows:
        score = row[-1]
        if score is None or isinstance(score, bool) or not math.isfinite(float(score)):
            logger.warning("Skipping non-finite score row %s", row)
            continue
        out.append((*row[:-1], float(score)))
    return out


def upsert_scores_for_dates(rows: list[tuple[date, str, float]]) -> int:
    """Upsert ``(date, category, score)`` rows into ``daily_category_scores``.

    Never deletes, and never writes a non-finite score (those rows are skipped). Returns
    the number of rows written, or -1 when the write failed.
    """
    return _upsert_dated(
        _finite_rows(rows, 3),
        postgres_sql="""
            INSERT INTO daily_category_scores (date, category, score)
            VALUES (%s, %s, %s)
            ON CONFLICT (date, category) DO UPDATE SET score = EXCLUDED.score""",
        sqlite_sql="""
            INSERT INTO daily_category_scores (date, category, score)
            VALUES (?, ?, ?)
            ON CONFLICT(date, category) DO UPDATE SET score = excluded.score""")


def upsert_composite_for_dates(rows: list[tuple[date, float]]) -> int:
    """Upsert ``(date, composite)`` rows into ``daily_scores``. Same rules as above."""
    return _upsert_dated(
        _finite_rows(rows, 2),
        postgres_sql="""
            INSERT INTO daily_scores (date, score)
            VALUES (%s, %s)
            ON CONFLICT (date) DO UPDATE SET score = EXCLUDED.score""",
        sqlite_sql="""
            INSERT INTO daily_scores (date, score)
            VALUES (?, ?)
            ON CONFLICT(date) DO UPDATE SET score = excluded.score""")


# One round trip per page of rows instead of per row: a 15-minute single-row transaction was closed by Neon.
UPSERT_PAGE_SIZE = 500


def _upsert_dated(rows: list[tuple], postgres_sql: str, sqlite_sql: str) -> int:
    if not rows:
        return 0
    conn = get_connection()
    if not conn:
        return -1
    db_type = get_db_type()
    try:
        with conn:
            cursor = conn.cursor()
            if db_type == "postgres":
                import psycopg2.extras
                psycopg2.extras.execute_batch(cursor, postgres_sql, rows, page_size=UPSERT_PAGE_SIZE)
            else:
                cursor.executemany(sqlite_sql, [(d.isoformat(), *rest) for d, *rest in rows])
        return len(rows)
    except Exception as e:
        logger.error(f"Failed to upsert dated scores: {e}")
        return -1
    finally:
        conn.close()


_EVENT_COLUMNS = (
    "id", "title", "region", "corridors", "severity", "trade_share_pct",
    "trade_share_basis", "opened", "updated", "closed", "evidence", "rationale",
)


def _iso_day(value) -> str | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)[:10]


def _json_list(text) -> list:
    import json

    try:
        value = json.loads(text) if text else []
    except (TypeError, ValueError):
        return []
    return value if isinstance(value, list) else []


def load_open_disruption_events() -> list[dict]:
    """Return the register's open events (``closed`` is NULL), highest severity first.

    Returns [] when no database is configured. A failed query raises, so the
    register never mistakes a read error for "no open disruptions".
    """
    conn = get_connection()
    if not conn:
        return []
    try:
        cursor = conn.cursor()
        cursor.execute(
            f"SELECT {', '.join(_EVENT_COLUMNS)} FROM disruption_events "
            "WHERE closed IS NULL ORDER BY severity DESC, id ASC"
        )
        events = []
        for row in cursor.fetchall():
            event = dict(zip(_EVENT_COLUMNS, row))
            event["corridors"] = _json_list(event["corridors"])
            event["evidence"] = _json_list(event["evidence"])
            event["severity"] = float(event["severity"] or 0.0)
            event["trade_share_pct"] = float(event["trade_share_pct"] or 0.0)
            for key in ("opened", "updated", "closed"):
                event[key] = _iso_day(event[key])
            events.append(event)
        return events
    except Exception as e:
        logger.error("Failed to load disruption events: %s", e)
        raise
    finally:
        conn.close()


def upsert_disruption_events(events: list[dict]) -> None:
    """Insert or replace register events by id. Lists are stored as JSON text.

    No-op when no database is configured; a failed write raises.
    """
    import json

    if not events:
        return
    conn = get_connection()
    if not conn:
        return
    ph = "%s" if get_db_type() == "postgres" else "?"
    updates = ", ".join(f"{col} = EXCLUDED.{col}" for col in _EVENT_COLUMNS[1:])
    sql = (
        f"INSERT INTO disruption_events ({', '.join(_EVENT_COLUMNS)}) "
        f"VALUES ({', '.join([ph] * len(_EVENT_COLUMNS))}) "
        f"ON CONFLICT (id) DO UPDATE SET {updates}"
    )
    try:
        with conn:
            cursor = conn.cursor()
            for event in events:
                cursor.execute(sql, (
                    event["id"], event.get("title"), event.get("region"),
                    json.dumps(list(event.get("corridors") or [])),
                    float(event.get("severity") or 0.0), float(event.get("trade_share_pct") or 0.0),
                    event.get("trade_share_basis"), _iso_day(event.get("opened")),
                    _iso_day(event.get("updated")), _iso_day(event.get("closed")),
                    json.dumps(list(event.get("evidence") or [])), event.get("rationale"),
                ))
    except Exception as e:
        logger.error("Failed to upsert disruption events: %s", e)
        raise
    finally:
        conn.close()


def upsert_gauge_reading(day, gauge: str, value: float) -> None:
    """Insert or replace one daily gauge reading, keyed by (date, gauge).

    No-op when no database is configured; a failed write raises.
    """
    conn = get_connection()
    if not conn:
        return
    ph = "%s" if get_db_type() == "postgres" else "?"
    sql = (
        f"INSERT INTO gauge_readings (date, gauge, value) VALUES ({ph}, {ph}, {ph}) "
        "ON CONFLICT (date, gauge) DO UPDATE SET value = EXCLUDED.value"
    )
    try:
        with conn:
            conn.cursor().execute(sql, (_iso_day(day), gauge, float(value)))
    except Exception as e:
        logger.error("Failed to upsert gauge reading: %s", e)
        raise
    finally:
        conn.close()
