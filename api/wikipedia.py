from __future__ import annotations

import json
import logging
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from json import JSONDecodeError
from urllib.error import HTTPError, URLError

from .observability import log_event, truncate

logger = logging.getLogger(__name__)


# MediaWiki pages with many links require pagination via `plcontinue`. Continuation
# requests can be significantly slower and occasionally time out. We therefore:
# - avoid `pllimit=max` to reduce pagination pressure
# - cap number of continuation calls
# - treat continuation failures as partial results (do not fail the whole article)
DEFAULT_PL_LIMIT = 200
MAX_CONTINUATIONS = 3

# Wikipedia requests should be paced to avoid 429s.
MIN_REQUEST_INTERVAL_S = 0.35  # ~3 requests/sec
_rate_limit_lock = threading.Lock()
_last_request_at = 0.0


class WikipediaError(Exception):
    pass


class WikipediaArticleNotFound(WikipediaError):
    pass


class WikipediaRateLimited(WikipediaError):
    pass


def _throttle() -> None:
    global _last_request_at
    if MIN_REQUEST_INTERVAL_S <= 0:
        return
    with _rate_limit_lock:
        now = time.monotonic()
        wait_s = MIN_REQUEST_INTERVAL_S - (now - _last_request_at)
        if wait_s > 0:
            time.sleep(wait_s)
            now = time.monotonic()
        _last_request_at = now


def _retry_after_seconds(exc: HTTPError, *, default: float = 5.0) -> float:
    try:
        raw = exc.headers.get("Retry-After")
        if raw is None:
            return float(default)
        value = float(raw)
        return value if value > 0 else float(default)
    except Exception:
        return float(default)


def _network_backoff_seconds(attempt: int) -> float:
    # Keep it simple: short linear backoff. Retries are meant to smooth occasional
    # stalls and timeouts, not to keep hammering Wikipedia.
    return min(2.0, 0.5 * (attempt + 1))


@dataclass(frozen=True)
class WikipediaArticle:
    title: str
    text: str
    links: list[str]


def _wikipedia_api_get(
    params: dict[str, str],
    *,
    base_url: str = "https://en.wikipedia.org/w/api.php",
    timeout_s: float = 20.0,
    max_retries: int = 2,
) -> dict:
    query = urllib.parse.urlencode(params)
    url = f"{base_url}?{query}"
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "wordfreq-api/1.0 (contact: none)",
        },
    )

    retries = max(0, int(max_retries))
    for attempt in range(retries + 1):
        started = time.perf_counter()
        _throttle()
        try:
            with urllib.request.urlopen(request, timeout=timeout_s) as response:
                payload = response.read().decode("utf-8")
                try:
                    data = json.loads(payload)
                    log_event(
                        logger,
                        level=logging.INFO,
                        event="wikipedia.api.get.ok",
                        url=truncate(url, max_len=200),
                        timeout_s=timeout_s,
                        attempt=attempt,
                        retries=retries,
                        elapsed_ms=round((time.perf_counter() - started) * 1000.0, 3),
                    )
                    return data
                except JSONDecodeError as exc:
                    log_event(
                        logger,
                        level=logging.WARNING,
                        event="wikipedia.api.get.invalid_json",
                        url=truncate(url, max_len=200),
                        timeout_s=timeout_s,
                        attempt=attempt,
                        retries=retries,
                        elapsed_ms=round((time.perf_counter() - started) * 1000.0, 3),
                    )
                    raise WikipediaError("Invalid JSON from Wikipedia API") from exc
        except HTTPError as exc:
            if exc.code == 429 and attempt < retries:
                sleep_s = _retry_after_seconds(exc, default=5.0)
                log_event(
                    logger,
                    level=logging.WARNING,
                    event="wikipedia.api.get.rate_limited",
                    url=truncate(url, max_len=200),
                    status_code=exc.code,
                    timeout_s=timeout_s,
                    attempt=attempt,
                    retries=retries,
                    sleep_s=sleep_s,
                    elapsed_ms=round((time.perf_counter() - started) * 1000.0, 3),
                )
                time.sleep(sleep_s)
                continue

            event_name = (
                "wikipedia.api.get.rate_limited"
                if exc.code == 429
                else "wikipedia.api.get.http_error"
            )
            log_event(
                logger,
                level=logging.WARNING,
                event=event_name,
                url=truncate(url, max_len=200),
                status_code=exc.code,
                timeout_s=timeout_s,
                attempt=attempt,
                retries=retries,
                elapsed_ms=round((time.perf_counter() - started) * 1000.0, 3),
            )
            if exc.code == 429:
                raise WikipediaRateLimited("Wikipedia API rate limited (429)") from exc
            raise WikipediaError(f"Wikipedia API HTTP error: {exc.code}") from exc
        except (URLError, TimeoutError) as exc:
            elapsed_ms = round((time.perf_counter() - started) * 1000.0, 3)
            if attempt < retries:
                sleep_s = _network_backoff_seconds(attempt)
                log_event(
                    logger,
                    level=logging.WARNING,
                    event="wikipedia.api.get.network_retry",
                    url=truncate(url, max_len=200),
                    timeout_s=timeout_s,
                    attempt=attempt,
                    retries=retries,
                    sleep_s=sleep_s,
                    elapsed_ms=elapsed_ms,
                )
                time.sleep(sleep_s)
                continue

            log_event(
                logger,
                level=logging.WARNING,
                event="wikipedia.api.get.network_error",
                url=truncate(url, max_len=200),
                timeout_s=timeout_s,
                attempt=attempt,
                retries=retries,
                elapsed_ms=elapsed_ms,
            )
            raise WikipediaError("Wikipedia API network error") from exc

    raise WikipediaError("Wikipedia API request failed")


def fetch_article(
    title: str,
    *,
    timeout_s: float = 20.0,
    include_links: bool = True,
) -> WikipediaArticle:
    """Fetch plaintext extract and (optionally) main-namespace links for a Wikipedia article.

    Uses MediaWiki API:
    - extracts: `prop=extracts&explaintext=1`
    - links (optional): `prop=links&plnamespace=0&pllimit=max` (with continuation)

    Set include_links=False to avoid fetching links entirely.
    Raises WikipediaArticleNotFound if the page doesn't exist.
    """
    if not isinstance(title, str) or not title.strip():
        raise ValueError("title must be a non-empty string")

    started = time.perf_counter()
    normalized_title = title.strip()

    links: list[str] = []
    continue_params: dict[str, str] = {}
    page_title: str | None = None
    extract_text: str | None = None
    continuations = 0

    if not include_links:
        params: dict[str, str] = {
            "action": "query",
            "format": "json",
            "redirects": "1",
            "titles": normalized_title,
            "prop": "extracts",
            "explaintext": "1",
        }
        data = _wikipedia_api_get(params, timeout_s=timeout_s)

        pages = (data.get("query") or {}).get("pages") or {}
        page = next(iter(pages.values()), None)
        if not isinstance(page, dict):
            raise WikipediaError("Unexpected Wikipedia API response")
        if page.get("missing") is not None:
            raise WikipediaArticleNotFound(normalized_title)

        page_title = page.get("title") or normalized_title
        extract_text = page.get("extract") or ""
    else:
        while True:
            params = {
                "action": "query",
                "format": "json",
                "redirects": "1",
                "titles": normalized_title,
                "prop": "extracts|links",
                "explaintext": "1",
                "plnamespace": "0",
                "pllimit": str(DEFAULT_PL_LIMIT),
            }
            params.update(continue_params)

            if continue_params:
                if continuations >= MAX_CONTINUATIONS:
                    log_event(
                        logger,
                        level=logging.INFO,
                        event="wikipedia.fetch_article.continuation_capped",
                        requested_title=truncate(normalized_title),
                        canonical_title=truncate(page_title or normalized_title),
                        continuations=continuations,
                        max_continuations=MAX_CONTINUATIONS,
                    )
                    break
                continuations += 1

            try:
                data = _wikipedia_api_get(params, timeout_s=timeout_s)
            except WikipediaError as exc:
                # If we already have the first page, treat continuation failure as partial links.
                if continue_params and (
                    extract_text is not None or page_title is not None or links
                ):
                    log_event(
                        logger,
                        level=logging.WARNING,
                        event="wikipedia.fetch_article.continuation_failed",
                        requested_title=truncate(normalized_title),
                        canonical_title=truncate(page_title or normalized_title),
                        continuations=continuations,
                        links_so_far=len(links),
                        error=str(exc),
                    )
                    break
                raise

            pages = (data.get("query") or {}).get("pages") or {}
            # MediaWiki returns a dict keyed by pageid.
            page = next(iter(pages.values()), None)
            if not isinstance(page, dict):
                raise WikipediaError("Unexpected Wikipedia API response")

            if page.get("missing") is not None:
                raise WikipediaArticleNotFound(normalized_title)

            page_title = page_title or page.get("title") or normalized_title
            if extract_text is None:
                extract_text = page.get("extract") or ""

            page_links = page.get("links") or []
            for link in page_links:
                if not isinstance(link, dict):
                    continue
                linked_title = link.get("title")
                if isinstance(linked_title, str) and linked_title:
                    links.append(linked_title)

            cont = data.get("continue")
            if not isinstance(cont, dict):
                break
            continue_params = {k: str(v) for k, v in cont.items()}

    # Deduplicate while preserving order
    seen: set[str] = set()
    unique_links: list[str] = []
    for t in links:
        key = t.strip().lower()
        if not key or key in seen:
            continue
        seen.add(key)
        unique_links.append(t)

    article = WikipediaArticle(
        title=str(page_title), text=str(extract_text or ""), links=unique_links
    )
    log_event(
        logger,
        level=logging.INFO,
        event="wikipedia.fetch_article.ok",
        requested_title=truncate(normalized_title),
        canonical_title=truncate(article.title),
        include_links=bool(include_links),
        links=len(article.links),
        text_chars=len(article.text),
        elapsed_ms=round((time.perf_counter() - started) * 1000.0, 3),
    )
    return article
