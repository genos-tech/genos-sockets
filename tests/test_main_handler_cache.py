"""Unit tests for the TTL cache + helpers in django_request_handlers.main_handler.

Focus: cached_get (miss-then-cache, hit served from cache, errors not cached,
ttl<=30 routing) and invalidate_cache (no-arg clears all, prefix-scoped evict).

The caches (_cache_30s / _cache_60s) are MODULE-LEVEL globals that persist across
tests, so each test clears both in setUp AND tearDown to stay deterministic. We
patch django_request_handlers.main_handler.http_request_with_token because
cached_get calls it as a module global, so the patch takes effect and nothing
hits the network.
"""
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from django_request_handlers.main_handler import (
    _cache_30s,
    _cache_60s,
    cached_get,
    drop_cached,
    invalidate_cache,
)

HANDLER = "django_request_handlers.main_handler.http_request_with_token"


class CacheTestBase(unittest.TestCase):
    def setUp(self):
        # Globals persist across tests; clear both caches before each test.
        invalidate_cache()
        self.assertEqual(len(_cache_30s), 0)
        self.assertEqual(len(_cache_60s), 0)

    def tearDown(self):
        invalidate_cache()


class TestCachedGetMissThenHit(CacheTestBase):

    @patch(HANDLER)
    def test_miss_calls_through_and_caches(self, mock_http):
        mock_http.return_value = {"value": 1}

        result = cached_get(access_token="tok", url="users/")

        self.assertEqual(result, {"value": 1})
        mock_http.assert_called_once()
        # Default ttl=60 → entry lands in the 60s cache.
        self.assertEqual(len(_cache_60s), 1)
        self.assertEqual(len(_cache_30s), 0)

    @patch(HANDLER)
    def test_second_identical_call_served_from_cache(self, mock_http):
        mock_http.return_value = {"value": 1}

        first = cached_get(access_token="tok", url="users/")
        second = cached_get(access_token="tok", url="users/")

        self.assertEqual(first, second)
        self.assertEqual(first, {"value": 1})
        # Hit on the second call → django still only contacted once.
        self.assertEqual(mock_http.call_count, 1)

    @patch(HANDLER)
    def test_access_token_excluded_from_cache_key(self, mock_http):
        """Different tokens, same (url, queries) → still a cache hit. The
        access_token is intentionally excluded from the key."""
        mock_http.return_value = {"value": 1}

        first = cached_get(access_token="tok-A", url="users/", queries={"team_id": "t1"})
        second = cached_get(access_token="tok-B", url="users/", queries={"team_id": "t1"})

        self.assertEqual(first, second)
        self.assertEqual(mock_http.call_count, 1)

    @patch(HANDLER)
    def test_different_queries_are_distinct_keys(self, mock_http):
        mock_http.side_effect = [{"value": 1}, {"value": 2}]

        r1 = cached_get(access_token="tok", url="users/", queries={"id": "1"})
        r2 = cached_get(access_token="tok", url="users/", queries={"id": "2"})

        self.assertEqual(r1, {"value": 1})
        self.assertEqual(r2, {"value": 2})
        self.assertEqual(mock_http.call_count, 2)
        self.assertEqual(len(_cache_60s), 2)

    @patch(HANDLER)
    def test_query_order_independent_key(self, mock_http):
        """Cache key sorts query items, so insertion order does not matter."""
        mock_http.return_value = {"value": 1}

        cached_get(access_token="tok", url="users/", queries={"a": "1", "b": "2"})
        cached_get(access_token="tok", url="users/", queries={"b": "2", "a": "1"})

        self.assertEqual(mock_http.call_count, 1)
        self.assertEqual(len(_cache_60s), 1)

    @patch(HANDLER)
    def test_forwards_token_and_get_method_on_miss(self, mock_http):
        mock_http.return_value = {"value": 1}

        cached_get(access_token="tok", url="users/", queries={"id": "1"})

        self.assertEqual(mock_http.call_count, 1)
        kwargs = mock_http.call_args.kwargs
        self.assertEqual(kwargs["access_token"], "tok")
        self.assertEqual(kwargs["url"], "users/")
        self.assertEqual(kwargs["queries"], {"id": "1"})
        # cached_get always issues a GET.
        from django_request_handlers.main_handler import methodType
        self.assertEqual(kwargs["method"], methodType.GET)


class TestCachedGetErrorNotCached(CacheTestBase):

    @patch(HANDLER)
    def test_error_result_is_not_cached(self, mock_http):
        mock_http.return_value = {"error": "boom"}

        first = cached_get(access_token="tok", url="users/")
        second = cached_get(access_token="tok", url="users/")

        # Error returned both times, never cached → backend hit twice.
        self.assertEqual(first, {"error": "boom"})
        self.assertEqual(second, {"error": "boom"})
        self.assertEqual(mock_http.call_count, 2)
        self.assertEqual(len(_cache_60s), 0)
        self.assertEqual(len(_cache_30s), 0)

    @patch(HANDLER)
    def test_error_then_success_caches_only_success(self, mock_http):
        mock_http.side_effect = [{"error": "transient"}, {"value": 1}, {"value": 1}]

        err = cached_get(access_token="tok", url="users/")
        ok = cached_get(access_token="tok", url="users/")
        ok2 = cached_get(access_token="tok", url="users/")

        self.assertEqual(err, {"error": "transient"})
        self.assertEqual(ok, {"value": 1})
        self.assertEqual(ok2, {"value": 1})
        # 1st (error, miss) + 2nd (miss, caches success); 3rd is a hit.
        self.assertEqual(mock_http.call_count, 2)
        self.assertEqual(len(_cache_60s), 1)


class TestCachedGetTtlRouting(CacheTestBase):

    @patch(HANDLER)
    def test_ttl_30_uses_30s_cache(self, mock_http):
        mock_http.return_value = {"value": 1}

        cached_get(access_token="tok", url="users/", ttl=30)

        # Boundary: predicate is `ttl <= 30`, so 30 routes to the 30s cache.
        self.assertEqual(len(_cache_30s), 1)
        self.assertEqual(len(_cache_60s), 0)

    @patch(HANDLER)
    def test_ttl_below_30_uses_30s_cache(self, mock_http):
        mock_http.return_value = {"value": 1}

        cached_get(access_token="tok", url="users/", ttl=10)

        self.assertEqual(len(_cache_30s), 1)
        self.assertEqual(len(_cache_60s), 0)

    @patch(HANDLER)
    def test_ttl_default_uses_60s_cache(self, mock_http):
        mock_http.return_value = {"value": 1}

        cached_get(access_token="tok", url="users/")

        self.assertEqual(len(_cache_60s), 1)
        self.assertEqual(len(_cache_30s), 0)

    @patch(HANDLER)
    def test_same_url_different_ttl_are_separate_caches(self, mock_http):
        """ttl=30 and ttl=60 hit DIFFERENT caches → second call re-misses."""
        mock_http.return_value = {"value": 1}

        cached_get(access_token="tok", url="users/", ttl=30)
        cached_get(access_token="tok", url="users/", ttl=60)

        self.assertEqual(mock_http.call_count, 2)
        self.assertEqual(len(_cache_30s), 1)
        self.assertEqual(len(_cache_60s), 1)


class TestInvalidateCache(CacheTestBase):

    @patch(HANDLER)
    def test_no_arg_clears_all(self, mock_http):
        mock_http.return_value = {"value": 1}
        cached_get(access_token="tok", url="users/", ttl=60)
        cached_get(access_token="tok", url="teams/", ttl=30)
        self.assertEqual(len(_cache_60s), 1)
        self.assertEqual(len(_cache_30s), 1)

        invalidate_cache()

        self.assertEqual(len(_cache_60s), 0)
        self.assertEqual(len(_cache_30s), 0)

    @patch(HANDLER)
    def test_prefix_evicts_only_matching_entries(self, mock_http):
        mock_http.return_value = {"value": 1}
        cached_get(access_token="tok", url="users/", ttl=60)
        cached_get(access_token="tok", url="teams/", ttl=60)
        self.assertEqual(len(_cache_60s), 2)

        invalidate_cache("users")

        # Only the "users/" entry evicted; "teams/" survives.
        remaining_urls = {k[0] for k in _cache_60s.keys()}
        self.assertEqual(remaining_urls, {"teams/"})
        self.assertEqual(len(_cache_60s), 1)

    @patch(HANDLER)
    def test_prefix_evicts_across_both_caches(self, mock_http):
        mock_http.return_value = {"value": 1}
        cached_get(access_token="tok", url="users/", ttl=60)
        cached_get(access_token="tok", url="users/", queries={"x": "1"}, ttl=30)
        cached_get(access_token="tok", url="teams/", ttl=60)
        cached_get(access_token="tok", url="teams/", queries={"x": "1"}, ttl=30)
        self.assertEqual(len(_cache_60s), 2)
        self.assertEqual(len(_cache_30s), 2)

        invalidate_cache("users")

        # "users/" gone from both caches; "teams/" remains in both.
        self.assertEqual({k[0] for k in _cache_60s.keys()}, {"teams/"})
        self.assertEqual({k[0] for k in _cache_30s.keys()}, {"teams/"})

    @patch(HANDLER)
    def test_prefix_matches_by_url_start(self, mock_http):
        """A prefix shorter than the full url still matches via startswith."""
        mock_http.return_value = {"value": 1}
        cached_get(access_token="tok", url="users/u1/", ttl=60)
        cached_get(access_token="tok", url="users/u2/", ttl=60)
        cached_get(access_token="tok", url="teams/t1/", ttl=60)
        self.assertEqual(len(_cache_60s), 3)

        invalidate_cache("users/")

        self.assertEqual({k[0] for k in _cache_60s.keys()}, {"teams/t1/"})

    @patch(HANDLER)
    def test_leading_slash_arg_is_stripped_before_match(self, mock_http):
        """invalidate_cache strips a single leading '/' from its argument.
        cached_get stores the RAW (unsanitized) url, so to evict an entry stored
        WITHOUT a leading slash you may pass the prefix either with or without
        the slash and it strips the arg's slash first."""
        mock_http.return_value = {"value": 1}
        cached_get(access_token="tok", url="users/", ttl=60)

        invalidate_cache("/users")  # leading slash stripped → "users"

        self.assertEqual(len(_cache_60s), 0)

    @patch(HANDLER)
    def test_prefix_arg_slash_asymmetry_with_stored_slashful_url(self, mock_http):
        """Surprising asymmetry: cached_get does NOT sanitize the stored url.
        A url cached WITH a leading slash ('/user/me') is NOT evicted by
        invalidate_cache('user') because '/user/me'.startswith('user') is False."""
        mock_http.return_value = {"value": 1}
        cached_get(access_token="tok", url="/user/me", ttl=60)
        self.assertEqual(len(_cache_60s), 1)

        invalidate_cache("user")  # arg has no leading slash to strip

        # No eviction: stored key[0] == "/user/me" does not start with "user".
        self.assertEqual(len(_cache_60s), 1)

    @patch(HANDLER)
    def test_non_matching_prefix_evicts_nothing(self, mock_http):
        mock_http.return_value = {"value": 1}
        cached_get(access_token="tok", url="users/", ttl=60)
        cached_get(access_token="tok", url="teams/", ttl=30)

        invalidate_cache("nonexistent")

        self.assertEqual(len(_cache_60s), 1)
        self.assertEqual(len(_cache_30s), 1)


class TestDropCached(CacheTestBase):
    """One person's entry, not every entry for the url (MIP-715's avatar refresh)."""

    @patch(HANDLER)
    def test_only_the_named_entry_is_asked_again(self, mock_http):
        mock_http.side_effect = [{"v": "mine"}, {"v": "theirs"}, {"v": "mine, fresh"}]
        cached_get(access_token="a", url="user/presence/teams/", queries={"user_id": "u1"}, ttl=30)
        cached_get(access_token="b", url="user/presence/teams/", queries={"user_id": "u2"}, ttl=30)

        drop_cached("user/presence/teams/", {"user_id": "u1"}, ttl=30)

        self.assertEqual(
            cached_get(
                access_token="a", url="user/presence/teams/", queries={"user_id": "u1"}, ttl=30
            ),
            {"v": "mine, fresh"},
        )
        self.assertEqual(
            cached_get(
                access_token="b", url="user/presence/teams/", queries={"user_id": "u2"}, ttl=30
            ),
            {"v": "theirs"},
        )
        self.assertEqual(mock_http.call_count, 3)

    def test_dropping_an_entry_that_is_not_there_is_fine(self):
        drop_cached("user/presence/teams/", {"user_id": "nobody"}, ttl=30)
        self.assertEqual(len(_cache_30s), 0)


if __name__ == "__main__":
    unittest.main()
