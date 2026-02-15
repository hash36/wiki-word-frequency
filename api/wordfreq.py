from __future__ import annotations

import logging
import math
import re
import time
from collections import Counter, deque
from collections.abc import Callable
from dataclasses import dataclass

from .observability import log_event, truncate
from .wikipedia import (
    WikipediaArticleNotFound,
    WikipediaError,
    WikipediaRateLimited,
    fetch_article,
)

_WORD_RE = re.compile(r"[A-Za-z]+(?:'[A-Za-z]+)?")

logger = logging.getLogger(__name__)


class WordFrequencyError(Exception):
    pass


class ArticleNotFoundError(WordFrequencyError):
    pass


class WikipediaFetchError(WordFrequencyError):
    pass


@dataclass(frozen=True)
class WordStats:
    count: int
    percentage: float


FetchArticle = Callable[[str], object]


def _fetch_with_optional_links(
    fetcher: Callable[..., object],
    title: str,
    *,
    include_links: bool,
) -> object:
    """Call fetcher(title, include_links=...) when supported; otherwise call fetcher(title)."""
    try:
        return fetcher(title, include_links=include_links)
    except TypeError as exc:
        # Compatibility: tests and custom fetchers may not accept the include_links kwarg.
        message = str(exc)
        if "include_links" in message and "unexpected keyword" in message:
            return fetcher(title)
        raise


def _tokenize(text: str) -> list[str]:
    return [m.group(0).lower() for m in _WORD_RE.finditer(text or "")]


def _compute_percentages(counts: Counter[str]) -> dict[str, WordStats]:
    total = sum(counts.values())
    if total <= 0:
        return {}
    result: dict[str, WordStats] = {}
    for word, count in counts.items():
        percentage = (count / total) * 100.0
        # Keep stable-ish floats for tests/clients.
        result[word] = WordStats(count=int(count), percentage=round(percentage, 6))
    return result


def _nearest_rank_percentile(values: list[int], percentile: int) -> int:
    """Return cutoff value at `percentile` using the nearest-rank method.

    percentile=0  -> min
    percentile=100 -> max
    """
    if not values:
        return 0
    p = max(0, min(100, int(percentile)))
    sorted_values = sorted(values)
    # nearest-rank: https://en.wikipedia.org/wiki/Percentile#The_nearest-rank_method
    rank = max(1, math.ceil((p / 100) * len(sorted_values)))
    idx = min(len(sorted_values) - 1, rank - 1)
    return int(sorted_values[idx])


def traverse_and_count_words(
    start_article: str,
    depth: int,
    *,
    fetcher: Callable[[str], object] | None = None,
    max_articles: int | None = 200,
) -> Counter[str]:
    """Traverse Wikipedia articles up to depth and return raw word counts."""
    if depth < 0:
        raise ValueError("depth must be non-negative")
    if fetcher is None:
        fetcher = fetch_article
    if max_articles is not None and max_articles <= 0:
        raise ValueError("max_articles must be positive or None")

    visited: set[str] = set()
    start_key = start_article.strip().lower()
    # Titles we've already seen either in the queue or already visited.
    # This prevents the same page being enqueued many times via different parents.
    seen: set[str] = {start_key} if start_key else set()
    queue: deque[tuple[str, int]] = deque([(start_article, 0)])
    counts: Counter[str] = Counter()
    fetched = 0
    max_queue_len = len(queue)
    enqueued_total = len(queue)
    started = time.perf_counter()

    log_event(
        logger,
        level=logging.INFO,
        event="wordfreq.traversal.start",
        start_article=truncate(start_article),
        depth=depth,
        max_articles=max_articles,
    )

    while queue:
        if len(queue) > max_queue_len:
            max_queue_len = len(queue)
        title, level = queue.popleft()
        key = title.strip().lower()
        if not key or key in visited:
            continue
        visited.add(key)
        if max_articles is not None and fetched >= max_articles:
            break

        try:
            article = _fetch_with_optional_links(fetcher, title, include_links=(level < depth))
        except WikipediaArticleNotFound as exc:
            is_root = level == 0 and key == start_key
            log_event(
                logger,
                level=logging.INFO,
                event="wordfreq.traversal.article_not_found",
                title=truncate(title),
                depth_level=level,
                is_root=is_root,
                articles_fetched=fetched,
                visited=len(visited),
            )
            # Root page missing should fail the request (API maps this to HTTP 404).
            # Missing linked pages should be skipped like other non-root failures.
            if is_root:
                raise ArticleNotFoundError(str(exc)) from exc
            continue
        except WikipediaRateLimited as exc:
            log_event(
                logger,
                level=logging.WARNING,
                event="wordfreq.traversal.rate_limited",
                title=truncate(title),
                depth_level=level,
                articles_fetched=fetched,
                visited=len(visited),
                error=str(exc),
            )
            # Root article must succeed; everything else can be skipped.
            if fetched == 0 and level == 0 and key == start_key:
                raise WikipediaFetchError(str(exc)) from exc
            continue
        except WikipediaError as exc:
            log_event(
                logger,
                level=logging.WARNING,
                event="wordfreq.traversal.upstream_error",
                title=truncate(title),
                depth_level=level,
                articles_fetched=fetched,
                visited=len(visited),
                error=str(exc),
            )
            # Root article must succeed; everything else can be skipped.
            if fetched == 0 and level == 0 and key == start_key:
                raise WikipediaFetchError(str(exc)) from exc
            continue
        fetched += 1

        # If the requested title redirects to a canonical title, mark it visited too
        canonical_title = getattr(article, "title", None)
        if isinstance(canonical_title, str) and canonical_title.strip():
            canonical_key = canonical_title.strip().lower()
            visited.add(canonical_key)
            seen.add(canonical_key)

        # duck-type expected fields
        text = getattr(article, "text", "")
        links = getattr(article, "links", [])
        for word in _tokenize(text):
            counts[word] += 1

        if level >= depth:
            continue
        enqueue_budget: int | None = None
        if max_articles is not None:
            # Avoid building a huge backlog: if the queue already contains enough
            # work to hit max_articles, don't enqueue more.
            enqueue_budget = max_articles - (fetched + len(queue))
            if enqueue_budget <= 0:
                continue
        if isinstance(links, list):
            for linked_title in links:
                if not isinstance(linked_title, str) or not linked_title.strip():
                    continue
                linked_key = linked_title.strip().lower()
                if linked_key in seen:
                    continue
                seen.add(linked_key)
                queue.append((linked_title, level + 1))
                enqueued_total += 1
                if enqueue_budget is not None:
                    enqueue_budget -= 1
                    if enqueue_budget <= 0:
                        break

    elapsed_ms = round((time.perf_counter() - started) * 1000.0, 3)
    log_event(
        logger,
        level=logging.INFO,
        event="wordfreq.traversal.done",
        start_article=truncate(start_article),
        depth=depth,
        max_articles=max_articles,
        articles_fetched=fetched,
        visited=len(visited),
        max_queue_len=max_queue_len,
        enqueued_total=enqueued_total,
        unique_words=len(counts),
        elapsed_ms=elapsed_ms,
    )

    return counts


def word_frequency_dictionary(
    article: str,
    depth: int,
    *,
    fetcher: Callable[[str], object] | None = None,
    max_articles: int | None = 200,
) -> dict[str, dict]:
    counts = traverse_and_count_words(article, depth, fetcher=fetcher, max_articles=max_articles)
    stats = _compute_percentages(counts)
    return {word: {"count": ws.count, "percentage": ws.percentage} for word, ws in stats.items()}


def keywords_dictionary(
    article: str,
    depth: int,
    ignore_list: list[str],
    percentile: int,
    *,
    fetcher: Callable[[str], object] | None = None,
    max_articles: int | None = 200,
) -> dict[str, dict]:
    ignore = {w.strip().lower() for w in (ignore_list or []) if isinstance(w, str) and w.strip()}

    counts = traverse_and_count_words(article, depth, fetcher=fetcher, max_articles=max_articles)
    for w in list(counts.keys()):
        if w in ignore:
            counts.pop(w, None)

    if not counts:
        return {}

    cutoff = _nearest_rank_percentile(list(counts.values()), percentile)
    filtered = Counter({w: c for w, c in counts.items() if c >= cutoff})
    stats = _compute_percentages(filtered)
    return {word: {"count": ws.count, "percentage": ws.percentage} for word, ws in stats.items()}
