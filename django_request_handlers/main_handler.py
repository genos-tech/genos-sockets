import threading
from concurrent.futures import ThreadPoolExecutor
from enum import Enum

import requests
from cachetools import TTLCache
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from config.config import DJANGO_BASEURL, Config
from utils.custom_logger import CustomLogger
from utils.internal_auth import relay_headers
from utils.refusal import refusal_of

logger = CustomLogger.setup_logger()


# Shared executor for parallel HTTP fanout from socket handlers. Under threading
# async_mode it uses OS threads; once gevent monkey-patches threading, each
# worker becomes a cooperative greenlet that yields on I/O — both modes work.
fanout_executor = ThreadPoolExecutor(max_workers=16, thread_name_prefix="ws-fanout")


# Only a GET is sent again after the API may have received it (a read timeout, a 502/503/504).
# A write is sent again only when the connection was never made, which urllib3 retries for
# every method: re-sending one the API accepted would do it twice (MIP-2908).
_session = requests.Session()
_adapter = HTTPAdapter(
    pool_connections=20,
    pool_maxsize=100,
    max_retries=Retry(
        total=2,
        backoff_factor=0.2,
        status_forcelist=[502, 503, 504],
        allowed_methods=frozenset(["GET"]),
    ),
)
_session.mount("http://", _adapter)
_session.mount("https://", _adapter)

# The same, but a read that times out is not sent again: for callers whose client retries.
_no_read_retry_session = requests.Session()
_no_read_retry_adapter = HTTPAdapter(
    pool_connections=20,
    pool_maxsize=100,
    max_retries=Retry(total=2, read=0, backoff_factor=0.2, allowed_methods=frozenset(["GET"])),
)
_no_read_retry_session.mount("http://", _no_read_retry_adapter)
_no_read_retry_session.mount("https://", _no_read_retry_adapter)

DEFAULT_TIMEOUT = (3, 10)

_cache_60s = TTLCache(maxsize=10_000, ttl=60)
_cache_30s = TTLCache(maxsize=10_000, ttl=30)
_cache_lock = threading.Lock()


class methodType(Enum):
    GET = "GET"
    POST = "POST"
    PUT = "PUT"
    DELETE = "DELETE"


def describe_response(response) -> str:
    """What to log about a Django answer a handler is turning down.

    The error `http_request_with_token` packs on failure (a status line and
    a URL), but only the keys of a body: a success-shaped answer missing
    the field the handler wanted carries comment text, names and emails
    (MIP-622).
    """
    if isinstance(response, dict):
        if "error" in response:
            return f"error={response['error']}"
        return f"keys={sorted(response)}"
    if isinstance(response, list):
        return f"list of {len(response)}"
    return type(response).__name__


def _sanitize_url(url):
    _url = url[1:] if url[0] == "/" else url
    return _url if _url[-1] == "/" else _url + "/"


def http_request_with_token(
    access_token: str,
    method: methodType,
    url: str,
    queries: dict = None,
    data: dict = None,
    headers: dict = None,
    retry_reads: bool = True,
):
    """
    Sends an HTTP POST request with an access token for authentication.

    :param base_url: The endpoint URL to send the POST request to.
    :param data: The payload to send in the request body (as a dictionary).
    :param access_token: The access token for authorization.
    :param headers: Optional additional headers.
    :param retry_reads: GET only. False sends a request that timed out just once.
    :return: Response object.
    """

    if queries is None:
        queries = {}
    if data is None:
        data = {}
    if headers is None:
        headers = {}

    # Add Authorization header
    headers["Authorization"] = f"Bearer {access_token}"
    headers["Content-Type"] = "application/json"
    headers.update(relay_headers(Config.SOCKETS_INTERNAL_SECRET, headers["Authorization"]))

    sanitized_url = f"{DJANGO_BASEURL}/{_sanitize_url(url)}"
    q = []
    for k, v in queries.items():
        q.append(f"{k}={v}")

    if q != []:
        sanitized_url += "?{}".format("&".join(q))

    try:
        match method:
            case methodType.GET:
                session = _session if retry_reads else _no_read_retry_session
                response = session.get(
                    sanitized_url, json=data, headers=headers, timeout=DEFAULT_TIMEOUT
                )
            case methodType.POST:
                response = _session.post(
                    sanitized_url, json=data, headers=headers, timeout=DEFAULT_TIMEOUT
                )
            case methodType.PUT:
                response = _session.put(
                    sanitized_url, json=data, headers=headers, timeout=DEFAULT_TIMEOUT
                )
            case methodType.DELETE:
                response = _session.delete(
                    sanitized_url, json=data, headers=headers, timeout=DEFAULT_TIMEOUT
                )
            case _:
                raise ValueError(f"Unexpected request type: {method}")

        response.raise_for_status()
        return response.json()

    except requests.exceptions.RequestException as e:
        refusal = _refusal_in(e.response)
        return {"error": str(e), **({"refusal": refusal} if refusal else {})}


def _refusal_in(response):
    """`refusal_of` for a failed `requests` answer; None when there is none, or it is no JSON."""
    if response is None:
        return None
    try:
        body = response.json()
    except ValueError:
        return None
    return refusal_of(response.status_code, body)


def cached_get(
    access_token: str,
    url: str,
    queries: dict = None,
    ttl: int = 60,
):
    """
    TTL-cached GET wrapper for read-mostly endpoints. Pass ttl=30 for endpoints
    whose underlying data changes more often (e.g. team membership), ttl=60 for
    stabler ones (user profile snapshots).

    The cache key is (url, queries) — access_token is intentionally excluded so
    multiple users share the same cached response for identical query
    parameters. On a miss the token is still forwarded to Django for
    authorization, but on a HIT Django is skipped entirely. **CALLER MUST
    INCLUDE WHATEVER IDENTIFIERS DJANGO AUTHORIZES ON INSIDE `queries`** (e.g.
    `team_id`, `user_id`) so the cache key encodes the authorization scope. Do
    NOT use this helper for endpoints whose response depends on the caller's
    identity beyond what's already in the query parameters. Staleness window is
    bounded by ttl seconds.
    """
    if queries is None:
        queries = {}

    cache = _cache_30s if ttl <= 30 else _cache_60s
    key = _cache_key(url, queries)

    with _cache_lock:
        cached = cache.get(key)
        if cached is not None:
            return cached

    result = http_request_with_token(
        access_token=access_token,
        method=methodType.GET,
        url=url,
        queries=queries,
    )

    if isinstance(result, dict) and "error" in result:
        return result

    with _cache_lock:
        cache[key] = result

    return result


def _cache_key(url: str, queries: dict) -> tuple:
    return (url, tuple(sorted((k, str(v)) for k, v in queries.items())))


def drop_cached(url: str, queries: dict = None, ttl: int = 60):
    """Forget one `cached_get` answer, so the next call asks Django again.

    Same `url` / `queries` / `ttl` as the `cached_get` it pairs with.
    Unlike `invalidate_cache(url)`, it leaves everyone else's entries for
    that url alone.
    """
    cache = _cache_30s if ttl <= 30 else _cache_60s
    with _cache_lock:
        cache.pop(_cache_key(url, queries or {}), None)


def invalidate_cache(url: str = None):
    """Clear cached responses; pass a url prefix to evict matching entries only."""
    with _cache_lock:
        if url is None:
            _cache_30s.clear()
            _cache_60s.clear()
            return
        prefix = url[1:] if url.startswith("/") else url
        for cache in (_cache_30s, _cache_60s):
            to_delete = [k for k in list(cache.keys()) if k[0].startswith(prefix)]
            for k in to_delete:
                del cache[k]
