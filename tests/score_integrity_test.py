"""Offline tests for score-integrity fixes: bounded AI output, the news
cache clock, no invented history, and failures never shown as measurements."""

from __future__ import annotations

import io
import time
import unittest
from unittest import mock

import pandas as pd

from config import AI_CACHE_TTL_SECONDS, PORT_PENALTY_MAX


class SeverityClampTests(unittest.TestCase):
    def test_out_of_range_severity_is_clamped(self):
        from data.news_alerts import _clamp_severity

        self.assertEqual(_clamp_severity(-60), -10.0)
        self.assertEqual(_clamp_severity(25), 10.0)
        self.assertEqual(_clamp_severity("-3.5"), -3.5)
        self.assertEqual(_clamp_severity(None), 0.0)


class FallbackBriefingTests(unittest.TestCase):
    def test_fallback_briefing_states_headlines_plainly_without_repeating_a_category(self):
        from data.news_alerts import _build_fallback_briefing

        alerts = [
            {"title": "Ships struck near Hormuz", "category": "energy", "severity": "high", "sentiment": -9, "source": "gCaptain"},
            {"title": "RICO case against freight brokers", "category": "geopolitical", "severity": "high", "sentiment": -8, "source": "The Loadstar"},
            {"title": "Autonomous logistics network launches", "category": "geopolitical", "severity": "high", "sentiment": -7, "source": "Logistics Viewpoints"},
            {"title": "Tariff ruling on steel imports", "category": "tariffs", "severity": "medium", "sentiment": -5, "source": "Reuters"},
        ]
        text = _build_fallback_briefing(alerts)
        bullets = [line for line in text.splitlines() if line.strip()]
        self.assertEqual(len(bullets), 3)
        self.assertNotIn("high priority after reports that", text)
        self.assertIn("Ships struck near Hormuz", text)
        self.assertIn("Tariff ruling on steel imports", text)
        self.assertNotIn("Autonomous logistics network launches", text)


class NewsCacheClockTests(unittest.TestCase):
    def test_refresh_due_uses_payload_timestamp(self):
        from data.news_alerts import _due

        now = time.time()
        self.assertTrue(_due({}, "ai_generated_at", AI_CACHE_TTL_SECONDS, now))
        self.assertFalse(_due({"ai_generated_at": now - 60}, "ai_generated_at", AI_CACHE_TTL_SECONDS, now))
        self.assertTrue(
            _due({"ai_generated_at": now - AI_CACHE_TTL_SECONDS - 1}, "ai_generated_at", AI_CACHE_TTL_SECONDS, now)
        )


class PortPenaltyTests(unittest.TestCase):
    def test_penalty_is_clamped_on_normalize(self):
        from data.port_analyst import _normalize_summaries

        out = _normalize_summaries(
            {"ports": [{"port": "Rotterdam", "summary": "x", "disruption_penalty": 400}]},
            ["Rotterdam"],
        )
        self.assertEqual(out["Rotterdam"]["disruption_penalty"], PORT_PENALTY_MAX)

    def test_aggregate_score_is_pure_and_bounded(self):
        from data.port_analyst import aggregate_disruption_score

        score, count, _ = aggregate_disruption_score(
            {"A": {"disruption_penalty": 0.0}, "B": {"disruption_penalty": 999.0}}
        )
        self.assertEqual(count, 2)
        self.assertEqual(score, 50.0)
        with self.assertRaises(ValueError):
            aggregate_disruption_score({})

    def test_port_prompt_forbids_invented_numbers(self):
        from data.port_analyst import SYSTEM_PROMPT

        self.assertIn("ONLY the news items", SYSTEM_PROMPT)
        self.assertIn("never state a number", SYSTEM_PROMPT)
        self.assertNotIn("expert knowledge", SYSTEM_PROMPT)


class AiFailureTests(unittest.TestCase):
    def test_failed_briefing_returns_empty_not_all_clear(self):
        from data import ai_analyst, llm

        with mock.patch.object(llm, "is_configured", return_value=True), \
             mock.patch.object(llm, "complete_text", side_effect=llm.LLMError("boom")):
            self.assertEqual(ai_analyst.generate_briefing([{"title": "x"}]), "")
            self.assertEqual(
                ai_analyst.generate_full_report(
                    [{"title": "x", "source": None, "description": None}]
                ),
                "",
            )

    def test_on_demand_briefing_failure_is_not_cached(self):
        from api import briefing

        with mock.patch.object(briefing, "generate_briefing", return_value=""), \
             mock.patch.object(briefing, "set_cached") as set_cached:
            briefing._generation_running = True
            briefing._generate_in_background([{"title": "x"}])
        set_cached.assert_not_called()
        self.assertFalse(briefing._generation_running)

    def test_on_demand_briefing_never_blocks_the_request(self):
        from api import briefing

        with mock.patch.object(briefing, "get_cached", side_effect=[{"alerts": [{"title": "x"}]}, None]), \
             mock.patch.object(briefing.threading, "Thread") as thread:
            briefing._generation_running = False
            result = briefing.get_on_demand_briefing()
        self.assertFalse(result["success"])
        thread.return_value.start.assert_called_once()


class NoInventedHistoryTests(unittest.TestCase):
    def test_weather_total_failure_is_flagged_not_75(self):
        from data.providers import weather

        provider = weather.WeatherProvider()
        with mock.patch.object(weather, "get_cached", return_value=None), \
             mock.patch.object(weather, "set_cached") as set_cached, \
             mock.patch.object(provider, "_fetch_chunk", side_effect=RuntimeError("down")):
            batch = provider.fetch_batch_port_weather([("Rotterdam", 51.9, 4.1)])
            self.assertIsNone(batch["Rotterdam"]["score"])
            set_cached.assert_not_called()
            with mock.patch.object(provider, "fetch_batch_port_weather", return_value=batch):
                with self.assertRaises(RuntimeError):
                    provider.fetch_current()

    def test_zero_celsius_is_a_reading(self):
        from data.providers.weather import _score_hub_current

        freezing = _score_hub_current({"temperature_2m": 0.0})
        mild = _score_hub_current({"temperature_2m": 20.0})
        self.assertLess(freezing, mild)


class GscpiParsingTests(unittest.TestCase):
    CSV = (
        "Date,Aug-26,Sep-26,Oct-26\n"
        "31-Jul-2026,0.79,0.94,0.93\n"
        "31-Aug-2026,#N/A,1.06,1.20\n"
        "30-Sep-2026,#N/A,#N/A,1.28\n"
    )

    def test_values_keyed_by_data_month_from_latest_vintage(self):
        from data import gscpi_client

        response = mock.Mock(content=self.CSV.encode(), raise_for_status=lambda: None)
        with mock.patch.object(gscpi_client, "get_cached", return_value=None), \
             mock.patch.object(gscpi_client, "set_cached"), \
             mock.patch.object(gscpi_client.requests, "get", return_value=response):
            series = gscpi_client.fetch_gscpi_series()
        self.assertEqual(series.loc["2026-09-30"], 1.28)
        self.assertEqual(series.loc["2026-08-31"], 1.20)
        self.assertEqual(series.loc["2026-07-31"], 0.93)

    # The layout the NY Fed switched to in December 2026: vintage headers as M/D/YYYY and
    # row labels with a two-digit year. Lines copied from the published file.
    CSV_DEC_2026 = (
        "Date,9/1/2026,10/1/2026,11/1/2026,12/1/2026\n"
        "30-Sep-97,-0.044131206,-0.567556727,-0.570421708,-0.570421708\n"
        "31-Aug-26,1.062404672,1.198477531,1.271031151,1.254799423\n"
        "30-Sep-26,#N/A,1.283844409,1.361180446,1.344682521\n"
        "31-Oct-26,#N/A,#N/A,1.261911181,1.242328129\n"
        "30-Nov-26,#N/A,#N/A,#N/A,1.078670907\n"
    )

    def _fetch(self, csv_text, stale=None, download_error=None):
        from data import gscpi_client

        def cached(key, ttl):
            return stale if ttl == gscpi_client._STALE_FALLBACK_TTL else None

        response = mock.Mock(content=csv_text.encode(), raise_for_status=lambda: None)
        with mock.patch.object(gscpi_client, "get_cached", side_effect=cached), \
             mock.patch.object(gscpi_client, "set_cached") as set_cached, \
             mock.patch.object(gscpi_client.requests, "get", return_value=response,
                               side_effect=download_error):
            try:
                return gscpi_client.fetch_gscpi_series()
            finally:
                self.cached_writes = set_cached.call_count

    def test_slash_dated_vintages_and_two_digit_year_rows_parse(self):
        series = self._fetch(self.CSV_DEC_2026)
        self.assertEqual(len(series), 5)
        self.assertEqual(series.index[-1], pd.Timestamp("2026-11-30"))
        self.assertAlmostEqual(series.loc["2026-11-30"], 1.078670907)
        # Each month reads its newest vintage (the right-most column), not an older one.
        self.assertAlmostEqual(series.loc["2026-10-31"], 1.242328129)
        self.assertAlmostEqual(series.loc["2026-08-31"], 1.254799423)
        # A two-digit year is 1997, never 2097.
        self.assertEqual(series.index[0], pd.Timestamp("1997-09-30"))

    def test_vintages_sort_by_date_not_by_text(self):
        # As text "10/1/2026" sorts before "9/1/2026"; the October vintage is the newer one.
        csv_text = "Date,10/1/2026,9/1/2026\n31-Aug-26,1.27,1.19\n"
        self.assertEqual(self._fetch(csv_text).loc["2026-08-31"], 1.27)

    def test_unknown_layout_raises_and_never_scores(self):
        for csv_text in (
            "Date,2026-11,2026-12\n31-Oct-26,1.26,1.24\n",       # unknown vintage headers
            "Date,11/1/2026,12/1/2026\n2026-10-31,1.26,1.24\n",  # unknown row labels
            "Date,11/1/2026,12/1/2026\n",                        # no rows
        ):
            with self.assertRaises(ValueError):
                self._fetch(csv_text)

    STALE = {"dates": ["2026-10-31"], "values": [1.26]}

    def test_unreadable_file_raises_even_with_a_stale_copy(self):
        # December 2026: the stale copy hid a new layout for a week. A file that arrives but
        # cannot be read must fail the provider so the category is flagged at once.
        for csv_text in ("Date,2026-12\n31-Oct-26,1.24\n", "<html><body>Service unavailable</body></html>"):
            with self.assertRaises(ValueError):
                self._fetch(csv_text, stale=self.STALE)
            self.assertEqual(self.cached_writes, 0)

    def test_failed_download_serves_the_stale_copy(self):
        import requests

        series = self._fetch("", stale=self.STALE, download_error=requests.ConnectionError("down"))
        self.assertEqual(series.loc["2026-10-31"], 1.26)
        with self.assertRaises(requests.ConnectionError):
            self._fetch("", stale=None, download_error=requests.ConnectionError("down"))


class NewsRelevanceTests(unittest.TestCase):
    def test_hobby_and_collectible_stories_are_irrelevant(self):
        from data.news_alerts import _is_irrelevant_article

        self.assertTrue(_is_irrelevant_article("el nino delays magic: the gathering trading cards"))
        self.assertTrue(_is_irrelevant_article("pokemon cards sell out"))
        self.assertTrue(_is_irrelevant_article("toy recall hits store shelves"))
        self.assertFalse(_is_irrelevant_article("port strike halts container terminal"))
        self.assertFalse(_is_irrelevant_article("toyota halts production after parts shortage"))
        self.assertTrue(_is_irrelevant_article("toys recalled over choking hazard"))
        self.assertTrue(_is_irrelevant_article("toy-maker opens new studio"))

    def test_consumer_goods_story_with_supply_chain_anchor_is_relevant(self):
        from data.news_alerts import _is_irrelevant_article

        self.assertFalse(_is_irrelevant_article("US tariffs on Chinese toys raise import costs"))
        self.assertFalse(_is_irrelevant_article("Video game console shipments held at Long Beach port"))
        self.assertFalse(_is_irrelevant_article("Chip shortage hits video game console production"))

    def test_anchor_matches_whole_words_only(self):
        from data.news_alerts import _is_irrelevant_article

        self.assertTrue(_is_irrelevant_article("pokemon cards are important to support fans"))

    def test_analysis_prompt_rules_out_consumer_product_delays(self):
        from data.ai_analyst import SYSTEM_PROMPT

        self.assertIn("consumer product shortages, launches or delivery delays", SYSTEM_PROMPT.lower())

    def test_briefing_cache_key_is_v19(self):
        from config import NEWS_BRIEFING_CACHE_KEY

        self.assertEqual(NEWS_BRIEFING_CACHE_KEY, "newsapi_briefing_v19")


if __name__ == "__main__":
    unittest.main()
