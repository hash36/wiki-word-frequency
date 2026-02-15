from dataclasses import dataclass
from unittest.mock import patch

from rest_framework.test import APITestCase

from api.wikipedia import WikipediaArticleNotFound, WikipediaError, _wikipedia_api_get
from api.wordfreq import keywords_dictionary, traverse_and_count_words, word_frequency_dictionary


@dataclass(frozen=True)
class _FakeArticle:
    title: str
    text: str
    links: list[str]


def _fake_fetcher_factory():
    # Small cyclic graph: A -> [B, C], B -> [A], C -> []
    articles = {
        "a": _FakeArticle(title="A", text="Apple apple banana.", links=["B", "C"]),
        "b": _FakeArticle(title="B", text="apple carrot", links=["A"]),
        "c": _FakeArticle(title="C", text="banana banana banana", links=[]),
    }
    call_counts: dict[str, int] = {}

    def fetch(title: str):
        key = title.strip().lower()
        call_counts[key] = call_counts.get(key, 0) + 1
        if key not in articles:
            raise WikipediaArticleNotFound(title)
        return articles[key]

    return fetch, call_counts


class WordFrequencyTests(APITestCase):
    def test_word_frequency_success(self):
        fake_fetch, _calls = _fake_fetcher_factory()
        with patch("api.wordfreq.fetch_article", side_effect=fake_fetch):
            response = self.client.get("/api/v1/word-frequency/", {"article": "A", "depth": 1})
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertIn("apple", payload)
        self.assertIn("banana", payload)
        self.assertIn("count", payload["apple"])
        self.assertIn("percentage", payload["apple"])

    def test_word_frequency_respects_max_articles(self):
        fake_fetch, calls = _fake_fetcher_factory()
        with patch("api.wordfreq.fetch_article", side_effect=fake_fetch):
            response = self.client.get(
                "/api/v1/word-frequency/",
                {"article": "A", "depth": 1, "max_articles": 1},
            )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        # With max_articles=1 only the start article is counted.
        self.assertEqual(payload["apple"]["count"], 2)
        self.assertEqual(payload["banana"]["count"], 1)
        self.assertNotIn("carrot", payload)
        self.assertEqual(calls.get("a"), 1)

    def test_word_frequency_missing_article(self):
        response = self.client.get("/api/v1/word-frequency/", {"depth": 1})
        self.assertEqual(response.status_code, 400)
        payload = response.json()
        self.assertIn("error", payload)
        self.assertEqual(payload["error"].get("code"), "validation_error")
        self.assertIn("details", payload["error"])
        self.assertIn("article", payload["error"]["details"])

    def test_word_frequency_invalid_depth(self):
        response = self.client.get("/api/v1/word-frequency/", {"article": "Python", "depth": "-1"})
        self.assertEqual(response.status_code, 400)
        payload = response.json()
        self.assertIn("depth", payload.get("error", {}).get("details", {}))

    def test_word_frequency_depth_upper_bound(self):
        response = self.client.get("/api/v1/word-frequency/", {"article": "Python", "depth": 999})
        self.assertEqual(response.status_code, 400)
        self.assertIn("depth", response.json().get("error", {}).get("details", {}))

    def test_word_frequency_invalid_max_articles(self):
        response = self.client.get(
            "/api/v1/word-frequency/",
            {"article": "Python", "depth": 0, "max_articles": 501},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("max_articles", response.json().get("error", {}).get("details", {}))

    def test_word_frequency_not_found_root_returns_404(self):
        def not_found(_title: str):
            raise WikipediaArticleNotFound("missing")

        with patch("api.wordfreq.fetch_article", side_effect=not_found):
            response = self.client.get(
                "/api/v1/word-frequency/",
                {"article": "Missing", "depth": 1},
            )
        self.assertEqual(response.status_code, 404)
        payload = response.json()
        self.assertEqual(payload.get("error", {}).get("code"), "article_not_found")

    def test_word_frequency_missing_linked_page_is_skipped(self):
        # Root exists and links to a missing page. The missing linked page should not
        # fail the request.
        def fetch(title: str):
            key = title.strip().lower()
            if key == "a":
                return _FakeArticle(title="A", text="Apple apple banana.", links=["Missing"])
            raise WikipediaArticleNotFound(title)

        with patch("api.wordfreq.fetch_article", side_effect=fetch):
            response = self.client.get(
                "/api/v1/word-frequency/",
                {"article": "A", "depth": 1, "max_articles": 10},
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["apple"]["count"], 2)
        self.assertEqual(payload["banana"]["count"], 1)


class KeywordsTests(APITestCase):
    def test_keywords_success(self):
        fake_fetch, _calls = _fake_fetcher_factory()
        with patch("api.wordfreq.fetch_article", side_effect=fake_fetch):
            response = self.client.post(
                "/api/v1/keywords/",
                {
                    "article": "A",
                    "depth": 1,
                    "ignore_list": ["carrot"],
                    "percentile": 100,
                },
                format="json",
            )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        # percentile=100 keeps only the highest-frequency word
        self.assertIn("banana", payload)
        self.assertNotIn("carrot", payload)

    def test_keywords_not_found(self):
        def not_found(_title: str):
            raise WikipediaArticleNotFound("missing")

        with patch("api.wordfreq.fetch_article", side_effect=not_found):
            response = self.client.post(
                "/api/v1/keywords/",
                {"article": "Missing", "depth": 0, "ignore_list": [], "percentile": 50},
                format="json",
            )
        self.assertEqual(response.status_code, 404)
        payload = response.json()
        self.assertEqual(payload.get("error", {}).get("code"), "article_not_found")

    def test_keywords_upstream_error(self):
        def boom(_title: str):
            raise WikipediaError("network")

        with patch("api.wordfreq.fetch_article", side_effect=boom):
            response = self.client.post(
                "/api/v1/keywords/",
                {"article": "A", "depth": 0, "ignore_list": [], "percentile": 50},
                format="json",
            )
        self.assertEqual(response.status_code, 502)
        payload = response.json()
        self.assertEqual(payload.get("error", {}).get("code"), "upstream_error")

    def test_keywords_missing_fields(self):
        response = self.client.post("/api/v1/keywords/", {"article": "Python"}, format="json")
        self.assertEqual(response.status_code, 400)
        payload = response.json()
        self.assertIn("error", payload)
        self.assertEqual(payload["error"].get("code"), "validation_error")
        self.assertIn("details", payload["error"])
        self.assertIn("depth", payload["error"]["details"])
        self.assertIn("ignore_list", payload["error"]["details"])
        self.assertIn("percentile", payload["error"]["details"])

    def test_keywords_invalid_ignore_list(self):
        response = self.client.post(
            "/api/v1/keywords/",
            {
                "article": "Python",
                "depth": 1,
                "ignore_list": ["ok", 123],
                "percentile": 50,
            },
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("ignore_list", response.json().get("error", {}).get("details", {}))

    def test_keywords_invalid_percentile_range(self):
        response = self.client.post(
            "/api/v1/keywords/",
            {
                "article": "Python",
                "depth": 1,
                "ignore_list": [],
                "percentile": 101,
            },
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("percentile", response.json().get("error", {}).get("details", {}))

    def test_keywords_depth_upper_bound(self):
        response = self.client.post(
            "/api/v1/keywords/",
            {"article": "Python", "depth": 999, "ignore_list": [], "percentile": 50},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("depth", response.json().get("error", {}).get("details", {}))

    def test_keywords_invalid_max_articles(self):
        response = self.client.post(
            "/api/v1/keywords/",
            {
                "article": "Python",
                "depth": 0,
                "ignore_list": [],
                "percentile": 50,
                "max_articles": 501,
            },
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("max_articles", response.json().get("error", {}).get("details", {}))


class OpenApiSchemaTests(APITestCase):
    def test_openapi_schema_contains_paths(self):
        response = self.client.get("/openapi/")
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertIn("openapi", payload)
        self.assertIn("paths", payload)
        self.assertIn("/api/v1/word-frequency/", payload["paths"])
        self.assertIn("/api/v1/keywords/", payload["paths"])


class WikipediaClientRetryTests(APITestCase):
    def test_wikipedia_api_get_retries_network_errors(self):
        class _FakeResponse:
            def __init__(self, payload: bytes):
                self._payload = payload

            def read(self):
                return self._payload

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

        payload = b'{"batchcomplete":true}'

        # First call: network error. Second call: success.
        from urllib.error import URLError

        side_effects = [URLError("timeout"), _FakeResponse(payload)]

        with patch("api.wikipedia.urllib.request.urlopen", side_effect=side_effects) as urlopen:
            with patch("api.wikipedia._throttle", return_value=None):
                with patch("api.wikipedia.time.sleep", return_value=None):
                    data = _wikipedia_api_get(
                        {"action": "query", "format": "json"},
                        timeout_s=0.01,
                        max_retries=1,
                    )

        self.assertTrue(data.get("batchcomplete"))
        self.assertEqual(urlopen.call_count, 2)


class WordFreqCoreLogicTests(APITestCase):
    def test_traversal_depth_0_does_not_fetch_links(self):
        calls: list[bool] = []

        def fetch(title: str, *, include_links: bool = True):
            calls.append(bool(include_links))
            return _FakeArticle(title=title, text="apple", links=["B"])  # links ignored at depth=0

        counts = traverse_and_count_words("A", depth=0, fetcher=fetch, max_articles=None)
        self.assertEqual(counts["apple"], 1)
        self.assertEqual(calls, [False])

    def test_traversal_fetches_links_only_when_traversing_deeper(self):
        calls: list[tuple[str, bool]] = []

        def fetch(title: str, *, include_links: bool = True):
            calls.append((title, bool(include_links)))
            key = title.strip().lower()
            if key == "a":
                return _FakeArticle(title="A", text="apple", links=["B"] if include_links else [])
            if key == "b":
                return _FakeArticle(title="B", text="banana", links=["C"] if include_links else [])
            if key == "c":
                return _FakeArticle(title="C", text="carrot", links=[])
            raise WikipediaArticleNotFound(title)

        counts = traverse_and_count_words("A", depth=1, fetcher=fetch, max_articles=None)
        self.assertEqual(counts["apple"], 1)
        self.assertEqual(counts["banana"], 1)
        # A(level 0): include_links True; B(level 1): include_links False
        self.assertEqual(calls, [("A", True), ("B", False)])

    def test_traversal_depth_and_loop_avoidance(self):
        fake_fetch, calls = _fake_fetcher_factory()
        counts = traverse_and_count_words("A", depth=1, fetcher=fake_fetch, max_articles=None)
        # A: apple(2) banana(1), B: apple(1) carrot(1), C: banana(3)
        self.assertEqual(counts["apple"], 3)
        self.assertEqual(counts["banana"], 4)
        self.assertEqual(counts["carrot"], 1)
        # Loop A<->B should not cause repeat fetches
        self.assertEqual(calls.get("a"), 1)
        self.assertEqual(calls.get("b"), 1)
        self.assertEqual(calls.get("c"), 1)

    def test_keywords_ignore_and_percentile(self):
        fake_fetch, _calls = _fake_fetcher_factory()
        result = keywords_dictionary(
            "A",
            depth=1,
            ignore_list=["carrot"],
            percentile=100,
            fetcher=fake_fetch,
            max_articles=None,
        )
        self.assertIn("banana", result)
        self.assertNotIn("apple", result)
        self.assertNotIn("carrot", result)

    def test_word_frequency_dictionary_format(self):
        fake_fetch, _calls = _fake_fetcher_factory()
        result = word_frequency_dictionary("A", depth=0, fetcher=fake_fetch, max_articles=None)
        self.assertEqual(result["apple"]["count"], 2)
        self.assertIn("percentage", result["apple"])

    def test_traversal_dedupes_at_enqueue_time(self):
        # Graph with converging edges that would otherwise enqueue duplicates:
        # A -> [B, C], B -> [D], C -> [D]
        def fetch(title: str, *, include_links: bool = True):
            key = title.strip().lower()
            if key == "a":
                return _FakeArticle(title="A", text="a", links=["B", "C"] if include_links else [])
            if key == "b":
                return _FakeArticle(title="B", text="b", links=["D"] if include_links else [])
            if key == "c":
                return _FakeArticle(title="C", text="c", links=["D"] if include_links else [])
            if key == "d":
                return _FakeArticle(title="D", text="d", links=[])
            raise WikipediaArticleNotFound(title)

        events: list[dict] = []

        def capture_event(_logger, *, event: str, **fields):
            events.append({"event": event, **fields})

        with patch("api.wordfreq.log_event", side_effect=capture_event):
            counts = traverse_and_count_words("A", depth=2, fetcher=fetch, max_articles=None)

        self.assertEqual(counts["a"], 1)
        self.assertEqual(counts["b"], 1)
        self.assertEqual(counts["c"], 1)
        self.assertEqual(counts["d"], 1)

        done = next(e for e in events if e.get("event") == "wordfreq.traversal.done")
        # Start queue has 1 (A), then B+C (+2), then D (+1). D should not be enqueued twice.
        self.assertEqual(done.get("enqueued_total"), 4)

    def test_traversal_does_not_enqueue_huge_backlog_with_max_articles(self):
        def fetch(title: str, *, include_links: bool = True):
            key = title.strip().lower()
            if key == "a":
                links = [f"X{i}" for i in range(1000)] if include_links else []
                return _FakeArticle(title="A", text="apple", links=links)
            return _FakeArticle(title=title, text="apple", links=[])

        events: list[dict] = []

        def capture_event(_logger, *, event: str, **fields):
            events.append({"event": event, **fields})

        with patch("api.wordfreq.log_event", side_effect=capture_event):
            traverse_and_count_words("A", depth=1, fetcher=fetch, max_articles=5)

        done = next(e for e in events if e.get("event") == "wordfreq.traversal.done")
        self.assertEqual(done.get("articles_fetched"), 5)
        # 1 initial (A) + 4 enqueued, then stop enqueuing.
        self.assertEqual(done.get("enqueued_total"), 5)
        self.assertEqual(done.get("max_queue_len"), 4)
