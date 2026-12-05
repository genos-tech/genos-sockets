"""Deep unit tests for utils/mention_handler.py.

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
  - new_mentions / update_mentions / new_task_comment_mentions /
    update_task_comment_mentions: the public fan-out functions — the exact
    POST/GET/DELETE Django calls they make, the empty-mentions skip, and the
    add/delete set-diff that the update_* pair computes from the previously-
    persisted set.

These functions are plain (non-SocketIO) helpers. The module binds
`http_request_with_token` and `methodType` at import time, so all Django
calls are mocked by patching `utils.mention_handler.http_request_with_token`.
"""

from unittest.mock import patch

import pytest

from django_request_handlers.main_handler import methodType
from socketio_events_v3._helpers import BackendError
from utils.mention_handler import (
    _collect_mentions,
    _invert_resolved,
    extractMentionedUsers,
    extractMentions,
    new_mentions,
    new_task_comment_mentions,
    resolve_groups,
    update_mentions,
    update_task_comment_mentions,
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


def test_extract_reads_table_cells_of_both_shapes():
    mention = {"type": "mention", "props": {"userId": "u-1"}}
    group = {"type": "mentionGroup", "props": {"groupId": 7}}
    cells = [[mention], {"type": "tableCell", "content": [group]}]
    table = {"type": "table", "content": {"type": "tableContent", "rows": [{"cells": cells}]}}
    handler = extractMentions()
    handler.extract([{"content": [], "children": [table]}])
    assert handler.user_ids == {"u-1"}
    assert handler.group_ids == {"7"}


def test_extract_ignores_a_malformed_table():
    handler = extractMentions()
    handler.extract([{"content": {"rows": [1, {"cells": 2}, {"cells": [3, {}]}]}}])
    assert handler.user_ids == set()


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


# ---------------------------------------------------------------------------
# Public fan-out functions: new_mentions / update_mentions /
# new_task_comment_mentions / update_task_comment_mentions.
#
# These were previously untested (only the extract/resolve/collect helpers
# above had coverage). Mocking shapes:
#   - new_*   : a single POST (plus a resolve POST iff the body has groups).
#   - update_*: a GET (fetch last-mentioned) THEN a DELETE and/or POST, so we
#     dispatch the mock on the `method` kwarg and assert against
#     call_args_list. The add/delete diffs are `list(set(...))`, and the
#     DELETE query is `",".join(...)`, so EVERY id assertion below is
#     order-independent (the joined string is split back into a set).
# Bodies use direct @mentions only (helper `_direct`) so _collect_mentions
# never adds a resolve hop and the update_* call sequence stays GET/DELETE/POST.
# ---------------------------------------------------------------------------

_CHAT_KEYS = {
    "team_id": "team-1",
    "chat_type": 2,
    "chat_id": "chat-1",
    "is_thread_binary": 0,
    "thread_id": "thread-1",
    "message_id": "msg-1",
}
_TASK_KEYS = {"team_id": "team-1", "task_id": "task-1", "comment_id": "c-1"}


def _direct(*user_ids):
    """A BlockNote body with one direct @mention per id (no groups)."""
    return [{"content": [{"type": "mention", "props": {"userId": u}} for u in user_ids]}]


def _get_then_none(get_return):
    """side_effect modelling the update_* call sequence: return `get_return`
    for the GET (last-mentioned fetch) and None for the follow-up
    DELETE/POST (their return values are unused)."""

    def _call(*, access_token=None, method=None, url=None, data=None, queries=None):
        return get_return if method == methodType.GET else None

    return _call


def _by_method(mock_http):
    """Map each call's method -> its kwargs. Each method fires at most once
    per update_* invocation, so keying by method is unambiguous."""
    return {c.kwargs["method"]: c.kwargs for c in mock_http.call_args_list}


# ----- new_mentions ---------------------------------------------------------

def test_new_mentions_posts_to_chat_mention_with_expected_payload():
    with patch("utils.mention_handler.http_request_with_token") as mock_http:
        ids, via = new_mentions("tok", _direct("u1", "u2"), _CHAT_KEYS)
        # direct-only body -> no resolve hop -> the single call is the POST.
        assert mock_http.call_count == 1
        kw = mock_http.call_args.kwargs
        assert kw["access_token"] == "tok"
        assert kw["method"] == methodType.POST
        assert kw["url"] == "chat/mention/"
        data = kw["data"]
        assert data["team_id"] == "team-1"
        assert data["chat_type"] == 2
        assert data["chat_id"] == "chat-1"
        assert data["is_thread_binary"] == 0
        assert data["thread_id"] == "thread-1"
        assert data["message_id"] == "msg-1"
        assert set(data["mentioned_user_ids"]) == {"u1", "u2"}
        # return values passed straight through from _collect_mentions.
        assert set(ids) == {"u1", "u2"}
        assert via == {}


def test_new_mentions_no_users_skips_post():
    with patch("utils.mention_handler.http_request_with_token") as mock_http:
        ids, via = new_mentions("tok", [], _CHAT_KEYS)
        mock_http.assert_not_called()
        assert ids == []
        assert via == {}


def test_new_mentions_group_expansion_posts_union_and_returns_via_map():
    def _dispatch(*, access_token=None, method=None, url=None, data=None, queries=None):
        if url == "mention-group/resolve/":
            return {"resolved": {"5": ["a", "b"]}}
        return None

    body = [{"content": [{"type": "mentionGroup", "props": {"groupId": 5}}]}]
    with patch(
        "utils.mention_handler.http_request_with_token", side_effect=_dispatch
    ) as mock_http:
        ids, via = new_mentions("tok", body, _CHAT_KEYS)
        # Two calls: resolve POST (inside _collect_mentions) + chat/mention POST.
        urls = [c.kwargs["url"] for c in mock_http.call_args_list]
        assert "mention-group/resolve/" in urls
        chat_call = next(
            c.kwargs for c in mock_http.call_args_list if c.kwargs["url"] == "chat/mention/"
        )
        assert set(chat_call["data"]["mentioned_user_ids"]) == {"a", "b"}
        assert set(ids) == {"a", "b"}
        # via-groups map is returned to the caller for the per-recipient filter.
        assert via == {"a": [5], "b": [5]}


# ----- update_mentions: GET (last) then DELETE (removed) and/or POST (added) -

def test_update_mentions_add_and_delete_diff():
    with patch(
        "utils.mention_handler.http_request_with_token",
        side_effect=_get_then_none(["u1", "u2"]),
    ) as mock_http:
        # Was {u1,u2}; now {u2,u3} -> remove u1, add u3.
        deleted, added, via = update_mentions("tok", _direct("u2", "u3"), _CHAT_KEYS)
        assert mock_http.call_count == 3  # GET + DELETE + POST
        by = _by_method(mock_http)
        # GET fetches the previously-persisted set with the message coords.
        assert by[methodType.GET]["url"] == "chat/mention/"
        assert by[methodType.GET]["queries"]["team_id"] == "team-1"
        assert by[methodType.GET]["queries"]["message_id"] == "msg-1"
        # DELETE removes u1 — comma-joined string, asserted order-independently.
        assert by[methodType.DELETE]["url"] == "chat/mention/"
        assert set(by[methodType.DELETE]["queries"]["mentioned_user_ids"].split(",")) == {"u1"}
        # POST adds u3 — list payload.
        assert set(by[methodType.POST]["data"]["mentioned_user_ids"]) == {"u3"}
        # returns (deleted, added, via) — both id lists are list(set(...)).
        assert set(deleted) == {"u1"}
        assert set(added) == {"u3"}
        assert via == {}


def test_update_mentions_no_change_skips_delete_and_post():
    with patch(
        "utils.mention_handler.http_request_with_token",
        side_effect=_get_then_none(["u1"]),
    ) as mock_http:
        deleted, added, via = update_mentions("tok", _direct("u1"), _CHAT_KEYS)
        # Nothing added or removed -> only the GET fires.
        assert mock_http.call_count == 1
        assert mock_http.call_args.kwargs["method"] == methodType.GET
        assert deleted == []
        assert added == []
        assert via == {}


def test_update_mentions_only_deletions():
    with patch(
        "utils.mention_handler.http_request_with_token",
        side_effect=_get_then_none(["u1", "u2"]),
    ) as mock_http:
        # Empty body -> everyone previously mentioned is removed; nothing added.
        deleted, added, via = update_mentions("tok", [], _CHAT_KEYS)
        by = _by_method(mock_http)
        assert set(by) == {methodType.GET, methodType.DELETE}  # no POST
        assert set(by[methodType.DELETE]["queries"]["mentioned_user_ids"].split(",")) == {
            "u1",
            "u2",
        }
        assert set(deleted) == {"u1", "u2"}
        assert added == []


def test_update_mentions_only_additions():
    with patch(
        "utils.mention_handler.http_request_with_token",
        side_effect=_get_then_none([]),
    ) as mock_http:
        # Nothing previously mentioned -> pure additions, no DELETE.
        deleted, added, via = update_mentions("tok", _direct("u1", "u2"), _CHAT_KEYS)
        by = _by_method(mock_http)
        assert set(by) == {methodType.GET, methodType.POST}  # no DELETE
        assert set(by[methodType.POST]["data"]["mentioned_user_ids"]) == {"u1", "u2"}
        assert deleted == []
        assert set(added) == {"u1", "u2"}


# ----- new_task_comment_mentions --------------------------------------------

def test_new_task_comment_mentions_posts_expected_payload():
    with patch("utils.mention_handler.http_request_with_token") as mock_http:
        ids = new_task_comment_mentions("tok", _direct("u1", "u2"), _TASK_KEYS)
        assert mock_http.call_count == 1
        kw = mock_http.call_args.kwargs
        assert kw["method"] == methodType.POST
        assert kw["url"] == "task/comment/mention/"
        data = kw["data"]
        assert data["team_id"] == "team-1"
        assert data["task_id"] == "task-1"
        assert data["comment_id"] == "c-1"
        assert set(data["mentioned_user_ids"]) == {"u1", "u2"}
        # task-comment variant returns the flat id list only (no via-map).
        assert set(ids) == {"u1", "u2"}


def test_new_task_comment_mentions_no_users_skips_post():
    with patch("utils.mention_handler.http_request_with_token") as mock_http:
        ids = new_task_comment_mentions("tok", [], _TASK_KEYS)
        mock_http.assert_not_called()
        assert ids == []


# ----- update_task_comment_mentions -----------------------------------------

def test_update_task_comment_mentions_add_and_delete_diff():
    with patch(
        "utils.mention_handler.http_request_with_token",
        side_effect=_get_then_none(["u1", "u2"]),
    ) as mock_http:
        deleted, added = update_task_comment_mentions("tok", _direct("u2", "u3"), _TASK_KEYS)
        assert mock_http.call_count == 3  # GET + DELETE + POST
        by = _by_method(mock_http)
        assert by[methodType.GET]["url"] == "task/comment/mention/"
        assert by[methodType.GET]["queries"]["task_id"] == "task-1"
        assert by[methodType.GET]["queries"]["comment_id"] == "c-1"
        assert set(by[methodType.DELETE]["queries"]["mentioned_user_ids"].split(",")) == {"u1"}
        assert set(by[methodType.POST]["data"]["mentioned_user_ids"]) == {"u3"}
        assert set(deleted) == {"u1"}
        assert set(added) == {"u3"}


def test_update_task_comment_mentions_no_change_skips_delete_and_post():
    with patch(
        "utils.mention_handler.http_request_with_token",
        side_effect=_get_then_none(["u1"]),
    ) as mock_http:
        deleted, added = update_task_comment_mentions("tok", _direct("u1"), _TASK_KEYS)
        assert mock_http.call_count == 1
        assert mock_http.call_args.kwargs["method"] == methodType.GET
        assert deleted == []
        assert added == []
