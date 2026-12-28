"""Offline tests for the IMF PortWatch chokepoint traffic module."""
import json
import os
import re
import time
from datetime import date, timedelta
from unittest import mock

import pandas as pd
import pytest

import config
from data import aggregator, cache, database, portwatch
from data.providers.chokepoints import ChokepointsProvider

HOUR = 3600
TODAY = date(2026, 12, 28)
LATEST = date(2026, 12, 20)     # newest day PortWatch has published
START = date(2026, 9, 1)


class _PortWatch:
    """PortWatch and the cache on a fake clock. Serves 100 transits a day per corridor up to
    ``latest`` (``values`` overrides single days) and refuses every request while ``refusing``."""

    def __init__(self):
        self.now, self.latest, self.refusing = 1_000_000.0, LATEST, False
        self.store, self.values, self.wheres = {}, {}, []

    def get_cached(self, key, ttl):
        hit = self.store.get(key)
        return hit[1] if hit and self.now - hit[0] <= ttl else None

    def set_cached(self, key, value):
        self.store[key] = (self.now, value)

    def query(self, where, fields, order=None, count=2000, offset=0):
        self.wheres.append(where)
        if self.refusing:
            raise RuntimeError("PortWatch error: {'code': 429}")
        if order == "date DESC":
            return [{"date": self.latest.isoformat()}]
        if offset:
            return []
        spans = re.findall(r"date >= DATE '([\d-]+)'(?: AND date <= DATE '([\d-]+)')?", where)
        rows = []
        for first, last in spans:
            day, end = date.fromisoformat(first), min(date.fromisoformat(last or "9999-12-31"), self.latest)
            while day <= end:
                rows += [{"date": day.isoformat(), "portid": pid, "capacity": 1.0,
                          "n_total": self.values.get((day, pid), 100)}
                         for pid in re.findall(r"chokepoint\d+", where)]
                day += timedelta(days=1)
        return rows

    def asked_from(self):
        """First day of the latest daily request."""
        return date.fromisoformat(re.search(r"date >= DATE '([\d-]+)'", self.wheres[-1]).group(1))


@pytest.fixture
def pw(monkeypatch):
    fake = _PortWatch()
    monkeypatch.setattr(portwatch, "get_cached", fake.get_cached)
    monkeypatch.setattr(portwatch, "set_cached", fake.set_cached)
    monkeypatch.setattr(portwatch, "_query", fake.query)
    monkeypatch.setattr(portwatch, "_now", lambda: fake.now)
    return fake


def test_compute_traffic_averages_and_orders_by_display_list():
    recent = [{"portid": "chokepoint6", "n_total": 4}, {"portid": "chokepoint6", "n_total": 2},
              {"portid": "chokepoint1", "n_total": 40}]
    baseline = [{"portid": "chokepoint6", "n_total": 100}, {"portid": "chokepoint6", "n_total": 50},
                {"portid": "chokepoint1", "n_total": 80}]
    out = portwatch.compute_traffic(recent, baseline, date(2026, 10, 18))
    names = [c["name"] for c in out["chokepoints"]]
    assert names == ["Hormuz", "Suez"]
    hormuz = out["chokepoints"][0]
    assert hormuz["recent_per_day"] == 3.0 and hormuz["normal_per_day"] == 75.0
    assert hormuz["pct_of_normal"] == 4
    assert out["as_of"] == "2026-10-18" and out["source"] == "IMF PortWatch"


def test_compute_traffic_skips_missing_or_zero_baselines():
    recent = [{"portid": "chokepoint2", "n_total": 5}, {"portid": "chokepoint5", "n_total": 5}]
    baseline = [{"portid": "chokepoint2", "n_total": 0}]
    assert portwatch.compute_traffic(recent, baseline, date(2026, 10, 18))["chokepoints"] == []


def test_month_window_handles_december():
    assert portwatch._month_window(2023, 12) == (date(2023, 12, 1), date(2023, 12, 31))


def test_quota_error_inside_an_http_200_reply_is_a_failure():
    body = {"error": {"code": 429, "message": "Unable to perform query. Too many requests."}}
    reply = mock.Mock(status_code=200, **{"json.return_value": body})
    with mock.patch.object(portwatch.requests, "get", return_value=reply):
        with pytest.raises(RuntimeError, match="429"):
            portwatch._query("1=1", "date")


# ------------------------------------------------------------------ daily data (the score)


def test_daily_refresh_asks_only_for_new_days_and_keeps_the_old_ones(pw):
    portwatch.fetch_chokepoint_daily(START)
    assert pw.asked_from() == START
    pw.now += 7 * HOUR
    pw.latest = LATEST + timedelta(days=2)
    df = portwatch.fetch_chokepoint_daily(START)
    assert pw.asked_from() == LATEST - timedelta(days=config.PORTWATCH_OVERLAP_DAYS)
    assert df["date"].min() == pd.Timestamp(START) and df["date"].max() == pd.Timestamp(pw.latest)
    assert len(df) == len(portwatch.PORTIDS) * ((pw.latest - START).days + 1)
    assert not df.duplicated(["date", "portid"]).any()
    asked = len(pw.wheres)
    pd.testing.assert_frame_equal(portwatch.fetch_chokepoint_daily(START), df)      # saved for next time
    assert len(pw.wheres) == asked


def test_daily_refresh_takes_revisions_but_not_blanks(pw):
    portwatch.fetch_chokepoint_daily(START)
    pw.now += 7 * HOUR
    pw.values = {(LATEST, "chokepoint6"): 7, (LATEST, "chokepoint1"): None}
    df = portwatch.fetch_chokepoint_daily(START)
    last = df[df["date"] == pd.Timestamp(LATEST)].set_index("portid")["n_total"]
    assert last["chokepoint6"] == 7 and last["chokepoint1"] == 100


def test_whole_window_is_read_again_once_a_day_for_old_revisions(pw):
    portwatch.fetch_chokepoint_daily(START)
    old = START + timedelta(days=3)
    pw.values = {(old, "chokepoint6"): 7}
    recent = LATEST - timedelta(days=config.PORTWATCH_OVERLAP_DAYS)
    asked = []
    for _ in range(8):                                       # two days of 6-hourly refreshes
        pw.now += 6 * HOUR + 60
        df = portwatch.fetch_chokepoint_daily(START)
        asked.append(pw.asked_from())
    assert asked == [recent, recent, recent, START] * 2
    assert df[(df["date"] == pd.Timestamp(old)) & (df["portid"] == "chokepoint6")]["n_total"].item() == 7


def test_refused_full_refresh_keeps_saved_data_and_is_tried_again(pw):
    good = portwatch.fetch_chokepoint_daily(START)
    pw.now += 25 * HOUR
    pw.refusing = True
    pd.testing.assert_frame_equal(portwatch.fetch_chokepoint_daily(START), good)
    pw.refusing = False
    pw.now += config.PORTWATCH_FAILURE_RETRY_SECONDS + 60
    portwatch.fetch_chokepoint_daily(START)
    assert pw.asked_from() == START


def test_daily_refresh_starts_from_the_corridor_furthest_behind(pw):
    behind = LATEST - timedelta(days=30)
    pw.values = {(behind + timedelta(days=i), "chokepoint2"): None for i in range(1, 31)}
    portwatch.fetch_chokepoint_daily(START)
    pw.now += 7 * HOUR
    pw.values = {}
    df = portwatch.fetch_chokepoint_daily(START)
    assert pw.asked_from() == behind - timedelta(days=config.PORTWATCH_OVERLAP_DAYS)
    assert df["n_total"].notna().all()


def test_daily_refresh_asks_for_everything_when_a_corridor_is_missing(pw):
    portwatch.fetch_chokepoint_daily(START)
    _, saved = pw.store["portwatch_daily_v1"]
    saved["rows"] = [r for r in saved["rows"] if r["portid"] != "chokepoint2"]
    pw.now += 7 * HOUR
    df = portwatch.fetch_chokepoint_daily(START)
    assert pw.asked_from() == START
    assert set(df["portid"]) == set(portwatch.PORTIDS.values())


def test_refused_refresh_serves_saved_data_and_waits_before_retrying(pw):
    good = portwatch.fetch_chokepoint_daily(START)
    pw.now += 7 * HOUR
    pw.refusing = True
    asked = len(pw.wheres)
    pd.testing.assert_frame_equal(portwatch.fetch_chokepoint_daily(START), good)
    assert len(pw.wheres) == asked + 1
    for _ in range(5):                                       # the next 5-minute cycles
        pw.now += 300
        pd.testing.assert_frame_equal(portwatch.fetch_chokepoint_daily(START), good)
    assert len(pw.wheres) == asked + 1
    pw.now += config.PORTWATCH_FAILURE_RETRY_SECONDS
    pw.refusing, pw.latest = False, LATEST + timedelta(days=1)
    assert portwatch.fetch_chokepoint_daily(START)["date"].max() == pd.Timestamp(pw.latest)


@pytest.mark.parametrize("reply", [
    [], [{"day": "2026-12-20", "port": "chokepoint6", "count": 3}],
    [{"date": "2026-12-20", "portid": "chokepoint6", "n_total": None, "capacity": None}]])
def test_unusable_refresh_reply_does_not_replace_saved_data(pw, monkeypatch, reply):
    good = portwatch.fetch_chokepoint_daily(START)
    saved = pw.store["portwatch_daily_v1"]
    pw.now += 7 * HOUR
    monkeypatch.setattr(portwatch, "_query", lambda *a, offset=0, **k: [] if offset else reply)
    pd.testing.assert_frame_equal(portwatch.fetch_chokepoint_daily(START), good)
    assert pw.store["portwatch_daily_v1"] is saved


def test_without_saved_data_a_refusal_raises_and_the_next_call_tries_again(pw):
    pw.refusing = True
    for _ in range(2):
        with pytest.raises(RuntimeError, match="429"):
            portwatch.fetch_chokepoint_daily(START)
    assert len(pw.wheres) == 2
    pw.refusing = False
    assert not portwatch.fetch_chokepoint_daily(START).empty


def test_saved_data_that_does_not_reach_back_far_enough_is_not_served(pw):
    """scripts/compute_anchors.py needs its whole window, never a shorter saved one."""
    portwatch.fetch_chokepoint_daily(START)
    pw.refusing = True
    with pytest.raises(RuntimeError, match="429"):
        portwatch.fetch_chokepoint_daily(START - timedelta(days=1))


def test_category_keeps_its_real_date_through_an_outage(pw, monkeypatch):
    monkeypatch.setattr(config, "SCORE_ANCHORS", {
        "chokepoint_weights": {name: 1 / 8 for name in portwatch.CORRIDORS},
        "chokepoint_baseline": {n: {str(m): 100.0 for m in range(1, 13)} for n in portwatch.PORTIDS}})
    today = [TODAY]
    monkeypatch.setattr("data.providers.chokepoints._today", lambda: today[0])
    provider = ChokepointsProvider()
    score, _ = provider.fetch_current()
    asked = len(pw.wheres)
    history = provider.fetch_history(config.HISTORY_DAYS)
    assert len(pw.wheres) == asked                           # one download serves both

    pw.refusing = True
    pw.now += 7 * HOUR
    again, meta = provider.fetch_current()
    assert again == score and meta["as_of"] == LATEST.isoformat() and meta["is_stale"] is False
    pd.testing.assert_series_equal(provider.fetch_history(config.HISTORY_DAYS), history)

    pw.now += 7 * 24 * HOUR
    today[0] += timedelta(days=7)                            # the data is now 15 days old
    _, meta = provider.fetch_current()
    assert meta["as_of"] == LATEST.isoformat() and meta["is_stale"] is True


# ------------------------------------------------------------------ traffic pane


def test_traffic_downloads_the_baseline_once_a_month(pw):
    first = portwatch.fetch_chokepoint_traffic()
    assert [c["pct_of_normal"] for c in first["chokepoints"]] == [100] * len(portwatch.CHOKEPOINTS)
    assert sum("2022-12-01" in w for w in pw.wheres) == 1
    pw.now += 7 * HOUR
    assert portwatch.fetch_chokepoint_traffic() == first
    assert sum("2022-12-01" in w for w in pw.wheres) == 1
    pw.now += 7 * HOUR
    pw.latest = date(2027, 1, 7)
    portwatch.fetch_chokepoint_traffic()
    assert sum("2022-01-01" in w for w in pw.wheres) == 1


def test_traffic_refusal_serves_the_saved_copy_and_waits(pw):
    good = portwatch.fetch_chokepoint_traffic()
    pw.now += 7 * HOUR
    pw.refusing = True
    asked = len(pw.wheres)
    for _ in range(5):
        assert portwatch.fetch_chokepoint_traffic() == good
        pw.now += 300
    assert len(pw.wheres) == asked + 1
    pw.now += portwatch._STALE_TTL
    assert portwatch.fetch_chokepoint_traffic() is None      # too old to show


def test_failure_marker_that_cannot_be_written_does_not_hide_saved_data(pw, monkeypatch):
    good = portwatch.fetch_chokepoint_daily(START)
    pw.now += 7 * HOUR
    pw.refusing = True

    def full_disk(key, value):
        raise OSError("disk full")

    monkeypatch.setattr(portwatch, "set_cached", full_disk)
    pd.testing.assert_frame_equal(portwatch.fetch_chokepoint_daily(START), good)


def test_topping_up_lets_go_of_days_before_the_window(pw):
    portwatch.fetch_chokepoint_daily(START)
    pw.now += 7 * HOUR
    later = START + timedelta(days=5)
    assert portwatch.fetch_chokepoint_daily(later)["date"].min() == pd.Timestamp(later)
    saved = pw.store["portwatch_daily_v1"][1]
    assert saved["start"] == later.isoformat() and saved["rows"][0]["date"] == later.isoformat()


# ------------------------------------------------------------------ surviving a deploy


class _Deploys:
    """The real disk cache and database code on scratch files. ``deploy`` empties the disk and
    the process memory, as Render does; the database stays."""

    def __init__(self, monkeypatch, tmp_path):
        self.monkeypatch, self.tmp_path, self.count, self.connections = monkeypatch, tmp_path, 0, 0
        self.service = _PortWatch()
        self.hour = pd.Timestamp("2026-12-28 15:00", tz="UTC")
        monkeypatch.setattr(portwatch, "_query", self.service.query)
        monkeypatch.setattr(database, "_resolve_db_config", lambda: ("sqlite", None))
        monkeypatch.setattr(database, "SQLITE_PATH", str(tmp_path / "gsc.db"))
        monkeypatch.setattr(aggregator, "_utc_hour", lambda: self.hour)
        database.init_db()
        connect = database.get_connection

        def counting():
            self.connections += 1
            return connect()

        monkeypatch.setattr(database, "get_connection", counting)
        self.deploy()

    def deploy(self):
        self.count += 1
        self.monkeypatch.setattr(cache, "_CACHE_DIR", self.tmp_path / f"disk{self.count}")
        self.monkeypatch.setattr(aggregator, "_portwatch_stored", {})
        aggregator._HOURLY.clear()

    def age_disk(self, seconds):
        for path in cache._CACHE_DIR.glob("*.json"):
            then = path.stat().st_mtime - seconds
            os.utime(path, (then, then))

    def cycle(self):
        """The PortWatch part of one aggregator cycle."""
        aggregator._restore_portwatch()
        out = portwatch.fetch_chokepoint_daily(START), portwatch.fetch_chokepoint_traffic()
        aggregator._store_portwatch()
        return out


@pytest.fixture
def deploys(monkeypatch, tmp_path):
    return _Deploys(monkeypatch, tmp_path)


def test_a_deploy_during_an_outage_starts_from_the_database_copy(deploys):
    daily, traffic = deploys.cycle()
    deploys.service.refusing = True
    deploys.deploy()
    again, traffic_again = deploys.cycle()
    pd.testing.assert_frame_equal(again, daily, check_dtype=False)
    assert traffic_again == traffic


def test_restored_data_keeps_its_real_age(deploys):
    deploys.cycle()
    deploys.age_disk(5 * HOUR)
    deploys.hour += pd.Timedelta(hours=1)
    deploys.cycle()                                          # stored again with its true age
    asked = len(deploys.service.wheres)
    deploys.deploy()
    deploys.cycle()
    assert len(deploys.service.wheres) == asked              # 5 hours old: still inside 6
    assert cache.get_cache_age_seconds("portwatch_daily_v1") == pytest.approx(5 * HOUR, abs=60)
    deploys.age_disk(2 * HOUR)
    deploys.service.latest = LATEST + timedelta(days=1)
    assert deploys.cycle()[0]["date"].max() == pd.Timestamp(deploys.service.latest)


def test_database_is_used_only_in_the_first_cycle_of_an_hour(deploys):
    aggregator._restore_portwatch()
    portwatch.fetch_chokepoint_daily(START)
    deploys.age_disk(HOUR)                                   # downloaded an hour ago
    deploys.cycle()
    assert deploys.connections == 2                          # one look for a copy, one write
    deploys.age_disk(7 * HOUR)                               # refreshed later in the same hour
    deploys.service.latest = LATEST + timedelta(days=1)
    deploys.cycle()
    assert deploys.connections == 2
    deploys.hour += pd.Timedelta(hours=1)
    deploys.cycle()
    assert deploys.connections == 3                          # the refreshed copy is stored
    assert database.load_source_copy("portwatch")["portwatch_daily_v1"]["data"]["rows"][-1]["date"] == "2026-12-21"
    before = deploys.connections
    deploys.hour += pd.Timedelta(hours=1)
    deploys.cycle()
    assert deploys.connections == before                     # nothing new, nothing written


def test_no_copy_and_no_portwatch_asks_the_database_once_an_hour(deploys):
    deploys.service.refusing = True
    for _ in range(3):
        aggregator._restore_portwatch()
        with pytest.raises(RuntimeError, match="429"):
            portwatch.fetch_chokepoint_daily(START)
        aggregator._store_portwatch()
    assert deploys.connections == 1
    assert database.load_source_copy("portwatch") is None


def test_database_trouble_never_breaks_the_cycle_and_is_retried(deploys, monkeypatch):
    deploys.cycle()
    deploys.deploy()
    deploys.service.refusing = True
    working = database.get_connection
    monkeypatch.setattr(database, "get_connection", mock.Mock(side_effect=OSError("database down")))
    aggregator._restore_portwatch()
    aggregator._store_portwatch()
    assert not portwatch.has_saved_daily()
    monkeypatch.setattr(database, "get_connection", working)
    assert not deploys.cycle()[0].empty                      # the next cycle, same hour


@pytest.mark.parametrize("copies", [
    None, [], {"portwatch_daily_v1": None}, {"portwatch_daily_v1": {"saved_at": 1, "data": [1]}},
    {"portwatch_daily_v1": {"saved_at": None, "data": {"start": "2026-09-01", "rows": [{}]}}},
    {"portwatch_daily_v0": {"saved_at": 1, "data": {"rows": [{}]}}}])
def test_unreadable_database_copy_is_ignored(deploys, copies):
    database.save_source_copy("portwatch", json.dumps(copies))
    deploys.connections = 0
    daily, _ = deploys.cycle()
    assert daily["date"].max() == pd.Timestamp(LATEST)


def test_restore_never_replaces_data_already_on_disk(deploys):
    deploys.cycle()
    old = {"portwatch_daily_v1": {"saved_at": time.time() - 60, "data": {"start": "2026-01-01", "rows": [{"a": 1}]}}}
    assert portwatch.restore_saved(old) == []
    assert cache.get_cached("portwatch_daily_v1")["start"] == START.isoformat()
