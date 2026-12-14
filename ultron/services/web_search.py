"""Web search and webpage retrieval."""

import html
import re
from urllib import parse as urlparse
from urllib import request as urlrequest
from urllib.error import HTTPError, URLError

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)
MAX_PAGE_TEXT_CHARS = 4000


def _search_result_url(value):
    """Normalize provider URLs, including Google's root-relative result redirects."""
    url = (value or "").strip()
    if url.startswith("//"):
        url = "https:" + url
    elif url.startswith("/"):
        parsed = urlparse.urlparse(url)
        if parsed.path == "/url":
            query = urlparse.parse_qs(parsed.query)
            target = next(iter(query.get("q", []) or query.get("url", [])), "")
            if target.startswith(("http://", "https://")):
                url = target
            else:
                url = urlparse.urljoin("https://www.google.com", url)
        elif parsed.path.startswith("/go/v1/"):
            url = urlparse.urljoin("https://www.google.com", url)
        else:
            return ""
    return url if url.startswith(("http://", "https://")) else ""


def search(query, max_results=5, timeout=5):
    """Search across available engines using the DDGS metasearch package.

    Returns a dict with:
      - ok (bool)
      - query (str)
      - results (list of {title, url, snippet})
      - error (str or None)
      - offline (bool)
    """
    cleaned_query = (query or "").strip()
    if not cleaned_query:
        return {
            "ok": False,
            "query": "",
            "results": [],
            "error": "Search query cannot be empty.",
            "offline": False,
        }

    try:
        from ddgs import DDGS
    except ImportError:
        return {
            "ok": False,
            "query": cleaned_query,
            "results": [],
            "error": "The search extension is missing. Install dependencies with pip install -r requirements.txt.",
            "offline": False,
        }

    try:
        matches = DDGS(timeout=max(1, int(timeout))).text(
            cleaned_query,
            max_results=max(1, min(int(max_results), 10)),
            backend="auto",
        )
    except Exception as error:
        message = str(error).strip()
        offline = any(
            term in message.lower()
            for term in ("connect", "network", "dns", "resolve", "timeout", "internet")
        )
        return {
            "ok": False,
            "query": cleaned_query,
            "results": [],
            "error": "Internet connection is unavailable." if offline else (message or "Search provider failed."),
            "offline": offline,
        }

    results = []
    for item in matches or []:
        if not isinstance(item, dict):
            continue
        title = (item.get("title") or "").strip()
        url = _search_result_url(item.get("href") or item.get("url") or item.get("link"))
        if url:
            results.append({
                "title": title or urlparse.urlparse(url).netloc or url,
                "url": url,
                "snippet": (item.get("body") or item.get("snippet") or "").strip(),
            })

    return {
        "ok": bool(results),
        "query": cleaned_query,
        "results": results,
        "error": None if results else "No search results were returned.",
        "offline": False,
    }


def fetch_page_text(url, timeout=6, max_chars=MAX_PAGE_TEXT_CHARS):
    """Retrieve and extract clean, readable text from a webpage."""
    parsed = urlparse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return {"ok": False, "error": "Invalid webpage URL.", "url": url}

    try:
        limit = max(200, min(int(max_chars), 2_000_000))
    except (TypeError, ValueError):
        limit = MAX_PAGE_TEXT_CHARS
    fetch_bytes = max(150000, min(limit * 4, 4_000_000))

    request = urlrequest.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml,text/plain"},
    )
    try:
        with urlrequest.urlopen(request, timeout=timeout) as response:
            content_type = response.headers.get("Content-Type", "")
            if "text" not in content_type and "html" not in content_type and "json" not in content_type:
                return {"ok": False, "error": "Unsupported media format.", "url": url}
            raw = response.read(fetch_bytes).decode("utf-8", "replace")
    except HTTPError as error:
        return {"ok": False, "error": f"Page returned HTTP {error.code}.", "url": url}
    except (URLError, TimeoutError, OSError) as error:
        return {"ok": False, "error": f"Failed to retrieve page: {error}", "url": url}

    # Strip scripts, styles, forms, and SVGs
    text = re.sub(r"<(script|style|svg|noscript|header|footer|nav)[^>]*>.*?</\1>", " ", raw, flags=re.DOTALL | re.IGNORECASE)
    # Strip HTML tags
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    # Collapse whitespace
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > limit:
        text = text[:limit].rstrip() + "… [truncated]"

    return {
        "ok": True,
        "url": url,
        "text": text or "No readable text content found.",
    }
