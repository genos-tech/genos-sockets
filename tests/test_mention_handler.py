"""Deep unit tests for backend/utils/mention_handler.py.

Focus (complements the shallow TestMentionHandler in test_utils.py):
  - extractMentions.extract: user_ids + group_ids collection, truthiness
    asymmetry (`if uid:` vs `if gid is not None:`), groupId str coercion,
    children recursion, malformed nodes.
  - _invert_resolved: {gid_str: [uid,...]} -> {uid_str: [gid_int,...]},
    int-typed group ids, non-numeric gid skip, None member lists.
  - resolve_groups: empty short-circuit (no HTTP), response unwrapping
    (None / missing "resolved"), and the exact Django call it makes.
  - _collect_mentions: extract + resolve + merge/dedupe across the
    direct/group union.

These functions are plain (non-SocketIO) helpers. The module binds
`http_request_with_token` and `methodType` at import time, so all Django
calls are mocked by patching `utils.mention_handler.http_request_with_token`.
"""

from unittest.mock import patch

import pytest

from django_request_handlers.main_handler import methodType
from socketio_events_v3._helpers import BackendError
from utils.mention_handler import (
    extractMentions,
    extractMentionedUsers,
    resolve_groups,
    _invert_resolved,
    _collect_mentions,
)


# ---------------------------------------------------------------------------
# extractMentions.extract — user_ids
# ---------------------------------------------------------------------------

def test_alias_points_at_extract_mentions():
    # Backwards-compat alias must be the same class.
    assert extractMentionedUsers is extractMentions


def test_extract_collects_user_and_group_ids_together():
    handler = extractMentions()
    handler.extract(
        [
            {
                "content": [
                    {"type": "text", "text": "hi"},
                    {"type": "mention", "props": {"userId": "u-1"}},
                    {"type": "mentionGroup", "props": {"groupId": 7}},
                ]
            }
        ]
    )
    assert handler.user_ids == {"u-1"}
    # groupId is coerced to str even though it arrived as int.
    assert handler.group_ids == {"7"}


def test_extract_falsy_userid_is_dropped():
    # userId guarded by `if uid:` -> empty/None/0 are NOT collected.
    handler = extractMentions()
    handler.extract(
        [
            {
                "content": [
                    {"type": "mention", "props": {"userId": ""}},
                    {"type": "mention", "props": {"userId": None}},
                    {"type": "mention", "props": {"userId": 0}},
                    {"type": "mention", "props": {}},  # missing userId
                    {"type": "mention", "props": {"userId": "keep"}},
                ]
            }
        ]
    )
    assert handler.user_ids == {"keep"}


def test_extract_groupid_zero_is_kept_as_string():
    # groupId guarded by `if gid is not None:` -> 0 is KEPT (unlike userId).
    handler = extractMentions()
    handler.extract(
        [{"content": [{"type": "mentionGroup", "props": {"groupId": 0}}]}]
    )
    assert handler.group_ids == {"0"}


def test_extract_groupid_empty_string_is_kept():
    # `if gid is not None` -> "" is still not None, so it is kept verbatim.
    handler = extractMentions()
    handler.extract(
        [{"content": [{"type": "mentionGroup", "props": {"groupId": ""}}]}]
    )
    assert handler.group_ids == {""}


def test_extract_groupid_missing_is_dropped():
    # No groupId prop -> .get returns None -> dropped.
    handler = extractMentions()
    handler.extract(
        [{"content": [{"type": "mentionGroup", "props": {}}]}]
    )
    assert handler.group_ids == set()


def test_extract_int_group_id_dedupes_with_str_form():
    # int 7 and str "7" coerce to the same set member.
    handler = extractMentions()
    handler.extract(
        [
            {
                "content": [
                    {"type": "mentionGroup", "props": {"groupId": 7}},
                    {"type": "mentionGroup", "props": {"groupId": "7"}},
                ]
            }
        ]
    )
    assert handler.group_ids == {"7"}


def test_extract_recurses_into_children_only():
    # extract recurses on `children`; mentions live in each node's flat
    # `content` list. Nested-content-within-a-content-item is NOT walked.
    handler = extractMentions()
    handler.extract(
        [
            {
                "content": [{"type": "mention", "props": {"userId": "top"}}],
                "children": [
                    {
                        "content": [
                            {"type": "mention", "props": {"userId": "kid"}},
                            {"type": "mentionGroup", "props": {"groupId": 3}},
                        ],
                        "children": [
                            {
                                "content": [
                                    {"type": "mention", "props": {"userId": "grandkid"}}
                                ]
                            }
                        ],
                    }
                ],
            }
        ]
    )
    assert handler.user_ids == {"top", "kid", "grandkid"}
    assert handler.group_ids == {"3"}


def test_extract_content_within_content_item_is_not_walked():
    # A mention buried inside another content item's nested "content"
    # (not via children) is invisible to the flat _check walk.
    handler = extractMentions()
    handler.extract(
        [
            {
                "content": [
                    {
                        "type": "paragraph",
                        "content": [{"type": "mention", "props": {"userId": "buried"}}],
                    }
                ]
            }
        ]
    )
    assert handler.user_ids == set()


def test_extract_ignores_non_dict_and_missing_content():
    handler = extractMentions()
    handler.extract(
        [
            "a string node",
            123,
            None,
            {"no_content_key": True},
            {"content": "not-a-list"},  # content present but not a list
            {"content": [{"type": "mention", "props": {"userId": "ok"}}]},
        ]
    )
    assert handler.user_ids == {"ok"}


def test_extract_check_skips_non_dict_content_children():
    # _check guards each content child with isinstance(c, dict).
    handler = extractMentions()
    handler.extract(
        [
            {
                "content": [
                    "raw text",
                    None,
                    42,
                    {"type": "mention", "props": {"userId": "survivor"}},
                ]
            }
        ]
    )
    assert handler.user_ids == {"survivor"}


def test_extract_empty_children_list_is_noop():
    # Falsy children ([]/None) short-circuits the recursion guard.
    handler = extractMentions()
    handler.extract(
        [
            {"content": [{"type": "mention", "props": {"userId": "u"}}], "children": []},
            {"content": [{"type": "mention", "props": {"userId": "v"}}], "children": None},
        ]
    )
    assert handler.user_ids == {"u", "v"}


def test_extract_empty_message_leaves_empty_sets():
    handler = extractMentions()
    handler.extract([])
    assert handler.user_ids == set()
    assert handler.group_ids == set()


# ---------------------------------------------------------------------------
# _invert_resolved
# ---------------------------------------------------------------------------

def test_invert_resolved_basic_maps_to_int_group_ids():
    out = _invert_resolved({"5": ["u1", "u2"]})
    assert out == {"u1": [5], "u2": [5]}
    # group ids are ints, not strings.
    assert all(isinstance(g, int) for groups in out.values() for g in groups)


def test_invert_resolved_user_in_two_groups():
    out = _invert_resolved({"5": ["u1"], "9": ["u1"]})
    # dict iteration order is not a contract -> sort before asserting.
    assert sorted(out["u1"]) == [5, 9]


def test_invert_resolved_coerces_int_user_ids_to_str_keys():
    out = _invert_resolved({"5": [1, 2]})
    assert out == {"1": [5], "2": [5]}
    assert all(isinstance(k, str) for k in out)


def test_invert_resolved_skips_non_numeric_group_key():
    out = _invert_resolved({"abc": ["u1"], "5": ["u2"]})
    # "abc" -> int() raises ValueError -> continue; only "5" survives.
    assert out == {"u2": [5]}


def test_invert_resolved_none_member_list_yields_no_entries():
    out = _invert_resolved({"5": None})
    assert out == {}


def test_invert_resolved_empty_member_list_yields_no_entries():
    out = _invert_resolved({"5": []})
    assert out == {}


def test_invert_resolved_empty_input():
    assert _invert_resolved({}) == {}


# ---------------------------------------------------------------------------
# resolve_groups (patch http_request_with_token)
# ---------------------------------------------------------------------------

def test_resolve_groups_empty_short_circuits_without_http():
    with patch("utils.mention_handler.http_request_with_token") as mock_http:
        result = resolve_groups("tok", set())
        assert result == {}
        mock_http.assert_not_called()


def test_resolve_groups_unwraps_resolved_key():
    with patch("utils.mention_handler.http_request_with_token") as mock_http:
        mock_http.return_value = {"resolved": {"5": ["u1", "u2"]}}
        result = resolve_groups("tok", {"5"})
        assert result == {"5": ["u1", "u2"]}


def test_resolve_groups_calls_django_with_expected_args():
    with patch("utils.mention_handler.http_request_with_token") as mock_http:
        mock_http.return_value = {"resolved": {}}
        resolve_groups("the-token", {"5", "9"})
        assert mock_http.call_count == 1
        kwargs = mock_http.call_args.kwargs
        assert kwargs["access_token"] == "the-token"
        assert kwargs["method"] == methodType.POST
        assert kwargs["url"] == "mention-group/resolve/"
        # set order is non-deterministic -> compare as a set.
        assert set(kwargs["data"]["group_ids"]) == {"5", "9"}


def test_resolve_groups_none_response_returns_empty():
    with patch("utils.mention_handler.http_request_with_token") as mock_http:
        mock_http.return_value = None
        assert resolve_groups("tok", {"5"}) == {}


def test_resolve_groups_missing_resolved_key_returns_empty():
    with patch("utils.mention_handler.http_request_with_token") as mock_http:
        mock_http.return_value = {"something_else": 1}
        assert resolve_groups("tok", {"5"}) == {}


def test_resolve_groups_null_resolved_value_returns_empty():
    # `.get("resolved") or {}` collapses an explicit None to {}.
    with patch("utils.mention_handler.http_request_with_token") as mock_http:
        mock_http.return_value = {"resolved": None}
        assert resolve_groups("tok", {"5"}) == {}


# ---------------------------------------------------------------------------
# _collect_mentions (patch http_request_with_token, used by resolve_groups)
# ---------------------------------------------------------------------------

def test_collect_mentions_direct_only_no_http_call():
    body = [{"content": [{"type": "mention", "props": {"userId": "u1"}}]}]
    with patch("utils.mention_handler.http_request_with_token") as mock_http:
        user_ids, via_groups = _collect_mentions("tok", body)
        # No group mentions -> resolve_groups short-circuits, no HTTP.
        mock_http.assert_not_called()
        assert set(user_ids) == {"u1"}
        assert via_groups == {}


def test_collect_mentions_group_expansion_and_via_map():
    body = [{"content": [{"type": "mentionGroup", "props": {"groupId": 5}}]}]
    with patch("utils.mention_handler.http_request_with_token") as mock_http:
        mock_http.return_value = {"resolved": {"5": ["a", "b"]}}
        user_ids, via_groups = _collect_mentions("tok", body)
        # set() round-trip in source -> assert order-independently.
        assert set(user_ids) == {"a", "b"}
        assert via_groups == {"a": [5], "b": [5]}


def test_collect_mentions_union_dedupes_direct_and_group():
    # "shared" is both directly mentioned and group-resolved -> appears once
    # in the flat list, but is NOT placed in the via-groups map only because
    # of the direct mention (the map reflects group membership regardless).
    body = [
        {
            "content": [
                {"type": "mention", "props": {"userId": "shared"}},
                {"type": "mention", "props": {"userId": "direct_only"}},
                {"type": "mentionGroup", "props": {"groupId": 5}},
            ]
        }
    ]
    with patch("utils.mention_handler.http_request_with_token") as mock_http:
        mock_http.return_value = {"resolved": {"5": ["shared", "group_only"]}}
        user_ids, via_groups = _collect_mentions("tok", body)
        # union + dedupe across direct and group-resolved.
        assert set(user_ids) == {"shared", "direct_only", "group_only"}
        assert len(user_ids) == 3  # "shared" not duplicated
        # via_groups keyed by every group-resolved user (incl. the shared one).
        assert via_groups == {"shared": [5], "group_only": [5]}
        # direct-only user never appears in the via-groups map.
        assert "direct_only" not in via_groups


def test_collect_mentions_coerces_int_direct_user_ids_to_str():
    body = [{"content": [{"type": "mention", "props": {"userId": 42}}]}]
    with patch("utils.mention_handler.http_request_with_token") as mock_http:
        user_ids, via_groups = _collect_mentions("tok", body)
        mock_http.assert_not_called()
        assert set(user_ids) == {"42"}
        assert via_groups == {}


def test_collect_mentions_empty_body():
    with patch("utils.mention_handler.http_request_with_token") as mock_http:
        user_ids, via_groups = _collect_mentions("tok", [])
        mock_http.assert_not_called()
        assert user_ids == []
        assert via_groups == {}


def test_collect_mentions_propagates_resolver_backend_error():
    # No try/except around the resolver -> a BackendError from the Django
    # call propagates out of _collect_mentions rather than silently
    # yielding empty mentions (no silent success).
    body = [{"content": [{"type": "mentionGroup", "props": {"groupId": 5}}]}]
    with patch("utils.mention_handler.http_request_with_token") as mock_http:
        mock_http.side_effect = BackendError("resolver down")
        with pytest.raises(BackendError):
            _collect_mentions("tok", body)


def test_collect_mentions_unresolved_group_drops_out():
    # Soft-deleted/unknown group resolves to empty -> no users, empty map.
    body = [{"content": [{"type": "mentionGroup", "props": {"groupId": 99}}]}]
    with patch("utils.mention_handler.http_request_with_token") as mock_http:
        mock_http.return_value = {"resolved": {"99": []}}
        user_ids, via_groups = _collect_mentions("tok", body)
        assert user_ids == []
        assert via_groups == {}
