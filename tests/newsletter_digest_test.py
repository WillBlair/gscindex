import os
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch
from urllib.error import URLError

from data.ai_analyst import generate_newsletter_stories
import scripts.send_newsletter as newsletter

ARTICLES = [
    {"title": "Port strike in Antwerp", "description": "Dockers walk out for 48 hours.", "source": "Example",
     "url": "https://example.com/a", "source_group": "ports_shipping", "published": "2026-11-04"},
    {"title": "Carrier raises rates", "description": "A carrier adds a $500 surcharge.", "source": "Other",
     "url": "https://example.com/b", "source_group": "ports_shipping", "published": "2026-11-04"},
]
STORIES = [
    {"headline": "Antwerp dockers strike for two days", "summary": "Dockers walked out.", "source": "Example",
     "url": "https://example.com/a"},
    {"headline": "Carrier adds $500 surcharge", "summary": "A new surcharge.", "source": "Other",
     "url": "https://example.com/b"},
    {"headline": "Third story", "summary": "Third.", "source": "X", "url": "https://example.com/c"},
]
TIER = {"label": "Stressed", "color": "#FF8A3D"}


class NewsletterDigestTests(unittest.TestCase):
    def test_no_articles_means_no_stories(self):
        self.assertEqual(generate_newsletter_stories([]), [])

    def test_stories_take_links_from_the_articles_never_from_claude(self):
        reply = {"stories": [
            {"article_id": 1, "headline": "Carrier adds surcharge", "summary": "It adds $500."},
            {"article_id": 9, "headline": "Made up", "summary": "No such article."},
            {"article_id": 1, "headline": "Duplicate", "summary": "Same article again."},
        ]}
        seen = []
        with (
            patch("data.llm.is_configured", lambda: True),
            patch("data.llm.complete_json", lambda prompt, **k: seen.append(prompt) or reply),
        ):
            stories = generate_newsletter_stories(ARTICLES)
        self.assertEqual(stories, [{"headline": "Carrier adds surcharge", "summary": "It adds $500.",
                                    "source": "Other", "url": "https://example.com/b"}])
        self.assertIn("Do not mention the index or any score", seen[0])
        self.assertNotIn("credible", seen[0])

    def test_stories_fall_back_to_the_feed_when_claude_fails(self):
        def boom(*a, **k):
            raise RuntimeError("down")
        with patch("data.llm.is_configured", lambda: True), patch("data.llm.complete_json", boom):
            stories = generate_newsletter_stories(ARTICLES)
        self.assertEqual([s["headline"] for s in stories], ["Port strike in Antwerp", "Carrier raises rates"])
        self.assertEqual(stories[0]["url"], "https://example.com/a")

    def test_subject_leads_with_the_top_story(self):
        self.assertEqual(newsletter.email_subject(48.5, TIER, -0.3, STORIES),
                         "Antwerp dockers strike for two days | Index 48.5 Stressed (\u22120.3)")
        self.assertEqual(newsletter.email_subject(48.5, TIER, None, []),
                         "Global Supply Chain Index: Index 48.5 Stressed")
        self.assertEqual(newsletter.email_preheader(STORIES), "Carrier adds $500 surcharge. Third story.")

    def test_email_is_the_briefing_only(self):
        html = newsletter.generate_html_email(STORIES, "https://gscindex.com/?utm_source=newsletter",
                                              "https://gscindex.com/unsubscribe?t=x", "PO Box 1")
        self.assertIn("Today's briefing", html)
        self.assertIn('href="https://example.com/a"', html)
        self.assertIn("SEE TODAY'S INDEX", html)
        self.assertIn("https://gscindex.com/?utm_source=forward", html)
        self.assertIn("PO Box 1", html)
        for gone in ("Chokepoint", "Biggest move", "since yesterday", "PortWatch"):
            self.assertNotIn(gone, html)
        text = newsletter.generate_text_email(STORIES, "https://gscindex.com", "https://u", "PO Box 1")
        self.assertIn("Example: https://example.com/a", text)
        self.assertIn("Unsubscribe: https://u", text)

    # ------------------------------------------------------------------ no repeats

    NOW = datetime(2026, 12, 19, 15, 1, tzinfo=timezone.utc)
    # The pair of emails that repeated: the Loadstar article led on Dec 18 and again on Dec 19.
    SENT_DEC_18 = {
        "send_date": date(2026, 12, 18), "headline": "Asia-Europe spot rates jump 15% in a week",
        "summary": "Drewry's World Container Index rose 15% week on week.", "source": "The Loadstar",
        "url": "https://theloadstar.com/ocean-carriers-pile-on-rate-hikes-and-surcharges-as-bookings-accelerate/",
    }

    def _feed(self):
        """Dec 19's feed: the article sent on Dec 18 (published 27 hours ago) and one new one."""
        return [
            {"title": "Ocean carriers pile on rate hikes and surcharges as bookings accelerate",
             "description": "Drewry's WCI rose 15%.", "source": "The Loadstar", "source_group": "ports_shipping",
             "url": self.SENT_DEC_18["url"] + "?utm_source=rss",
             "published": (self.NOW - timedelta(hours=27)).isoformat()},
            {"title": "Hormuz war insurance costs rise after latest wave of attacks",
             "description": "War risk cover is rising.", "source": "gCaptain", "source_group": "ports_shipping",
             "url": "https://gcaptain.com/hormuz-war-insurance-costs-rise-after-latest-wave-of-attacks/",
             "published": (self.NOW - timedelta(hours=5)).isoformat()},
        ]

    def _build(self, remembered, *, feed=None, persist=True, claude=None):
        """Run _build_daily_stories on NOW. Returns (stories, articles offered, kwargs, saves)."""
        offered, kwargs, saves = [], {}, []

        def generate(articles, **kw):
            offered.extend(articles)
            kwargs.update(kw)
            return claude(articles) if claude else STORIES[:2]

        with (
            patch("data.database.get_newsletter_stories", lambda since: list(remembered)),
            patch("data.database.save_newsletter_stories", lambda day, stories: saves.append((day, stories))),
            patch.object(newsletter, "fetch_rss_articles", lambda max_items: feed if feed is not None else self._feed()),
            patch.object(newsletter, "generate_newsletter_stories", generate),
        ):
            stories = newsletter._build_daily_stories(fallback_briefing="fallback", today=self.NOW,
                                                      persist=persist)
        return stories, offered, kwargs, saves

    def test_an_article_sent_yesterday_is_not_offered_again(self):
        stories, offered, kwargs, saves = self._build([self.SENT_DEC_18])
        self.assertEqual([a["source"] for a in offered], ["gCaptain"])
        self.assertEqual(kwargs["already_sent"], [self.SENT_DEC_18])
        self.assertEqual(saves, [(date(2026, 12, 19), stories)])

    def test_without_a_memory_the_same_article_would_be_offered(self):
        # Guards the test above: with nothing remembered the Dec 18 article is a candidate.
        _, offered, kwargs, _ = self._build([])
        self.assertEqual(sorted(a["source"] for a in offered), ["The Loadstar", "gCaptain"])
        self.assertEqual(kwargs["already_sent"], [])

    def test_a_retried_run_reuses_the_stories_stored_for_today(self):
        todays = [dict(story, send_date=date(2026, 12, 19)) for story in STORIES]

        def no_fetch(max_items):
            raise AssertionError("a retried run must not build new stories")

        with (
            patch("data.database.get_newsletter_stories", lambda since: [self.SENT_DEC_18, *todays]),
            patch("data.database.save_newsletter_stories", no_fetch),
            patch.object(newsletter, "fetch_rss_articles", no_fetch),
        ):
            result = newsletter._build_daily_stories(fallback_briefing="fallback", today=self.NOW)
        self.assertEqual(result, STORIES)

    def test_memory_reaches_back_the_configured_days(self):
        asked = []
        with (
            patch("data.database.get_newsletter_stories", lambda since: asked.append(since) or []),
            patch("data.database.save_newsletter_stories", lambda day, stories: None),
            patch.object(newsletter, "fetch_rss_articles", lambda max_items: []),
        ):
            newsletter._build_daily_stories(fallback_briefing="", today=self.NOW)
        self.assertEqual(asked, [date(2026, 12, 19) - timedelta(days=newsletter.config.NEWSLETTER_MEMORY_DAYS)])

    def test_a_dry_run_does_not_store_the_stories(self):
        stories, _, _, saves = self._build([], persist=False)
        self.assertEqual(stories, STORIES[:2])
        self.assertEqual(saves, [])

    def test_a_normal_day_reads_only_articles_since_the_last_email(self):
        feed = [{"title": f"Story {i}", "description": "", "source": f"S{i}", "source_group": "g",
                 "url": f"https://example.com/new-{i}", "published": (self.NOW - timedelta(hours=i + 1)).isoformat()}
                for i in range(newsletter.config.NEWSLETTER_MIN_ARTICLES)]
        feed.append({"title": "Two days old", "description": "", "source": "Old", "source_group": "g",
                     "url": "https://example.com/old", "published": (self.NOW - timedelta(hours=50)).isoformat()})
        _, offered, _, _ = self._build([], feed=feed)
        self.assertNotIn("Old", [a["source"] for a in offered])
        self.assertEqual(len(offered), newsletter.config.NEWSLETTER_MIN_ARTICLES)

    def test_a_thin_day_is_topped_up_with_older_unsent_articles(self):
        feed = [
            {"title": "New today", "description": "", "source": "A", "source_group": "g",
             "url": "https://example.com/new", "published": (self.NOW - timedelta(hours=3)).isoformat()},
            {"title": "Two days old, never sent", "description": "", "source": "B", "source_group": "g",
             "url": "https://example.com/unsent", "published": (self.NOW - timedelta(hours=50)).isoformat()},
            {"title": "Two days old, sent", "description": "", "source": "C", "source_group": "g",
             "url": self.SENT_DEC_18["url"], "published": (self.NOW - timedelta(hours=50)).isoformat()},
            {"title": "Four days old", "description": "", "source": "D", "source_group": "g",
             "url": "https://example.com/stale", "published": (self.NOW - timedelta(hours=96)).isoformat()},
        ]
        _, offered, _, _ = self._build([self.SENT_DEC_18], feed=feed)
        self.assertEqual([a["title"] for a in offered], ["New today", "Two days old, never sent"])

    def test_prompt_shows_claude_the_earlier_stories_and_forbids_repeats(self):
        seen = []
        reply = {"stories": [{"article_id": 0, "headline": "H", "summary": "S."}]}
        with (
            patch("data.llm.is_configured", lambda: True),
            patch("data.llm.complete_json", lambda prompt, **k: seen.append(prompt) or reply),
        ):
            generate_newsletter_stories(ARTICLES, already_sent=[self.SENT_DEC_18])
            generate_newsletter_stories(ARTICLES)
        with_memory, without = seen
        self.assertIn('<sent date="2026-12-18">Asia-Europe spot rates jump 15% in a week', with_memory)
        self.assertIn("Never send one of them", with_memory)
        self.assertIn("same event or the same data release", with_memory)
        self.assertNotIn("already_sent", without)
        self.assertNotIn("{", without.split("<article")[0])
        for prompt in seen:
            self.assertIn("One story per event", prompt)
            self.assertIn("Do not mention the index or any score", prompt)

    def test_stories_are_stored_and_read_back_and_the_first_save_wins(self):
        from data import database

        with tempfile.TemporaryDirectory() as folder:
            with (
                patch.object(database, "_resolve_db_config", lambda: ("sqlite", None)),
                patch.object(database, "SQLITE_PATH", os.path.join(folder, "news.db")),
            ):
                database.init_db()
                database.save_newsletter_stories(date(2026, 12, 18), STORIES)
                database.save_newsletter_stories(date(2026, 12, 18), STORIES[:1])  # a retry: ignored
                database.save_newsletter_stories(date(2026, 12, 19), STORIES[1:2])
                database.save_newsletter_stories(date(2026, 12, 20), [])
                both = database.get_newsletter_stories(date(2026, 12, 12))
                latest = database.get_newsletter_stories(date(2026, 12, 19))
        self.assertEqual([(s["send_date"], s["headline"]) for s in both], [
            (date(2026, 12, 18), "Antwerp dockers strike for two days"),
            (date(2026, 12, 18), "Carrier adds $500 surcharge"),
            (date(2026, 12, 18), "Third story"),
            (date(2026, 12, 19), "Carrier adds $500 surcharge"),
        ])
        self.assertEqual(both[0]["url"], "https://example.com/a")
        self.assertEqual(both[0]["source"], "Example")
        self.assertEqual([s["send_date"] for s in latest], [date(2026, 12, 19)])

    def test_build_stories_falls_back_to_the_dashboard_briefing(self):
        def offline(max_items):
            raise URLError("offline")
        with (
            patch("data.database.get_newsletter_stories", lambda since: []),
            patch("data.database.save_newsletter_stories", lambda day, stories: self.fail("nothing to store")),
            patch.object(newsletter, "fetch_rss_articles", offline),
        ):
            result = newsletter._build_daily_stories(fallback_briefing="• One\n• Two",
                                                     today=datetime(2026, 6, 7, tzinfo=timezone.utc))
        self.assertEqual([s["summary"] for s in result], ["One", "Two"])

    def test_html_email_escapes_story_text_and_drops_unsafe_links(self):
        stories = [{"headline": "<b>x</b>", "summary": "<script>alert('x')</script>", "source": "S",
                    "url": "javascript:alert(1)"}]
        html = newsletter.generate_html_email(stories, "https://gscindex.com")
        self.assertIn("&lt;script&gt;alert(&#x27;x&#x27;)&lt;/script&gt;", html)
        self.assertNotIn("<script>alert", html)
        self.assertNotIn("javascript:", html)

    # A snapshot whose Physical category was excluded: the composite is the stored one
    # (weights renormalized over the seven present categories), never recomputed.
    EXCLUDED_SNAPSHOT = {
        "current_scores": {"supply_chain": 52.5, "chokepoints": 36.1, "energy": 23.3, "tariffs": 46.2,
                           "geopolitical": 49.3, "freight": 77.2, "inputs": 41.9},
        "composite": 45.5,
        "excluded_categories": ["physical"],
        "degraded": True,
        "briefing": "• Hormuz transits remain low",
    }

    def test_local_fallback_uses_stored_composite_with_an_excluded_category(self):
        def offline(*args, **kwargs):
            raise URLError("offline")

        with (
            patch.object(newsletter, "urlopen", offline),
            patch("data.cache.get_cached_dashboard", lambda: dict(self.EXCLUDED_SNAPSHOT)),
        ):
            data = newsletter._fetch_dashboard_data("https://gscindex.com", "tok")

        self.assertEqual(data["composite_index"], 45.5)
        self.assertNotIn("physical", data["current_scores"])

    def _run_main(self, data):
        sent = []
        # NEWSLETTER_SECRET signs the unsubscribe link; set here so the test needs no local .env.
        env = {"WEBSITE_URL": "https://gscindex.com", "RECIPIENT_EMAIL": "", "NEWSLETTER_POSTAL_ADDRESS": "1 Main St",
               "NEWSLETTER_SECRET": "test-secret"}
        with (
            patch.object(sys, "argv", ["send_newsletter.py", "--dry-run"]),
            patch.dict(os.environ, env),
            patch.object(newsletter, "load_environment", lambda: None),
            patch("data.database.init_db", lambda: None),
            patch.object(newsletter, "_fetch_dashboard_data", lambda url, token: data),
            patch.object(newsletter, "_build_daily_stories", lambda **kwargs: []),
            patch("data.database.get_active_subscribers", lambda: ["a@example.com"]),
            patch("data.database.get_db_type", lambda: "sqlite"),
            patch("data.database.get_sent_today", lambda day: set()),
            patch.object(newsletter, "email_subject",
                         lambda score, tier, *a, **k: sent.append((score, tier["label"])) or ""),
            patch.object(newsletter, "generate_text_email", lambda *a, **k: ""),
            patch.object(newsletter, "generate_html_email", lambda *a, **k: ""),
            patch("builtins.print", lambda *a, **k: None),
        ):
            newsletter.main()
        return sent

    def test_main_sends_the_stored_composite_with_an_excluded_category(self):
        data = {
            "current_scores": self.EXCLUDED_SNAPSHOT["current_scores"],
            "briefing": "• Hormuz transits remain low",
            "composite_index": 45.5,
        }
        self.assertEqual(self._run_main(data), [(45.5, "Stressed")])

    def test_main_skips_without_a_composite(self):
        data = {
            "current_scores": self.EXCLUDED_SNAPSHOT["current_scores"],
            "briefing": "• Hormuz transits remain low",
            "composite_index": None,
        }
        with self.assertLogs("Newsletter", level="ERROR") as logs:
            self.assertEqual(self._run_main(data), [])
        self.assertIn("No composite available", "\n".join(logs.output))


if __name__ == "__main__":
    unittest.main()
