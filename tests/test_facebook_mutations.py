import base64
import json
from functools import partial

import pytest

from _features._facebook import (
    _archivePost,
    _createPost,
    _deletePost,
    _marketplace,
    _professional,
    _reactionPost,
    _registerOnProfile,
    _unFriend,
)


@pytest.mark.parametrize("module", [_deletePost, _archivePost])
@pytest.mark.parametrize("type_post", ["my_post", "others"])
def test_story_id_matches_session_and_post_type(mock_dataFB, module, type_post):
    stories = {}
    for owner in ("101", "202"):
        session = {**mock_dataFB, "FacebookID": owner}
        form = module._build_form(session, "42", type_post)
        variables = json.loads(form["variables"])["input"]
        assert variables["actor_id"] == owner
        stories[owner] = base64.b64decode(variables["story_id"], validate=True).decode()

    if type_post == "my_post":
        assert stories == {"101": "S:_I101:42", "202": "S:_I202:42"}
    else:
        assert stories == {"101": "S:_I101:42:42", "202": "S:_I202:42:42"}


POST_URL = "https://www.facebook.com/101/posts/42"
LISTING_URL = "https://www.facebook.com/marketplace/item/42"
PRO_ON = "profile_plus_onboarding_dialog_transition"
PRO_OFF = "profile_plus_rollback"

MUTATIONS = [
    pytest.param(
        _registerOnProfile._parse_response,
        "additional_profile_create",
        {"profile": {"id": "new-profile"}},
        {"success": 1, "messages": "Tạo trang cá nhân bổ sung thành công!"},
        id="additional-profile",
    ),
    pytest.param(
        partial(_reactionPost._parse_result, is_undo=False),
        "feedback_react",
        {"success": True},
        {"success": 1, "messages": "Thả reaction thành công!"},
        id="react",
    ),
    pytest.param(
        partial(_reactionPost._parse_result, is_undo=True),
        "feedback_react",
        {"success": True},
        {"success": 1, "messages": "Gỡ reaction thành công!"},
        id="undo-reaction",
    ),
    pytest.param(
        _unFriend._parse_result,
        "friend_remove",
        {"success": True},
        {"success": 1, "messages": "Xóa bạn bè thành công!"},
        id="unfriend",
    ),
    pytest.param(
        _createPost._parse_result,
        "story_create",
        {"story": {"url": POST_URL}},
        {"success": 1, "messages": "Tạo bài viết thành công!", "urlPost": POST_URL},
        id="create-post",
    ),
    pytest.param(
        _marketplace._parse_create_result,
        "marketplace_listing_create",
        {"listing": {"story": {"url": LISTING_URL, "id": "42"}}},
        {
            "success": 1,
            "messages": "Tạo bài bán hàng thành công!",
            "data": {"url": LISTING_URL, "id": "42"},
        },
        id="create-listing",
    ),
    pytest.param(
        partial(_professional._parse_response, enabled=True),
        PRO_ON,
        {"success": True},
        {"success": 1, "messages": "Bật trang cá nhân chuyên nghiệp thành công!"},
        id="professional-on",
    ),
    pytest.param(
        partial(_professional._parse_response, enabled=False),
        PRO_OFF,
        {"success": True},
        {"success": 1, "messages": "Tắt trang cá nhân chuyên nghiệp thành công!"},
        id="professional-off",
    ),
]


@pytest.mark.parametrize(("parse", "name", "node", "expected"), MUTATIONS)
def test_mutation_success_contract(parse, name, node, expected):
    assert parse({"data": {name: node}, "errors": []}) == expected


@pytest.mark.parametrize(("parse", "name", "node", "expected"), MUTATIONS)
def test_mutation_accepts_non_failure_metadata(parse, name, node, expected):
    payload = {
        "status": 200,
        "data": {"status": "OK", "errors": [], name: node},
        "extensions": {"success": False},
    }
    assert parse(payload) == expected


@pytest.mark.parametrize("scope", ["root", "data"])
@pytest.mark.parametrize(
    "failure",
    [
        {"success": False},
        {"success": "false"},
        {"status": "FAILED"},
        {"status": 0},
        {"error": "denied"},
        {"error_message": "denied"},
        {"errors": [{"message": "denied"}]},
    ],
)
def test_explicit_failure_overrides_partial_story(scope, failure):
    payload = {"data": {"story_create": {"story": {"url": POST_URL}}}}
    container = payload if scope == "root" else payload["data"]
    container.update(failure)

    result = _createPost._parse_result(payload)

    assert result["error"] == 1
    assert "success" not in result
    if "errors" in failure or "error_message" in failure:
        assert result["messages"] == "denied"


@pytest.mark.parametrize(
    "data",
    [
        {"friend_remove": {"success": True, "result": {"success": False}}},
        {"friend_remove": {"success": True, "results": [{"success": 0}]}},
        {"friend_remove": {"success": True}, "results": [{"success": False}]},
    ],
)
def test_unfriend_keeps_nested_failure_veto(data):
    result = _unFriend._parse_result({"data": data})

    assert result["error"] == 1
    assert "success" not in result


def test_unfriend_accepts_confirmed_result_with_nested_success():
    node = {"success": True, "results": [{"success": True}, {"id": "42"}]}

    assert _unFriend._parse_result({"data": {"friend_remove": node}})["success"] == 1


@pytest.mark.parametrize(("parse", "name", "node", "expected"), MUTATIONS)
def test_graphql_error_takes_priority_over_valid_data(parse, name, node, expected):
    payload = {"data": {name: node}, "errors": [{"message": "Mutation failed"}]}

    assert parse(payload) == {"error": 1, "messages": "Mutation failed"}


@pytest.mark.parametrize(("parse", "name", "node", "expected"), MUTATIONS)
@pytest.mark.parametrize("error", [{"error": 1}, {"errors": {"message": "Failed"}}])
def test_mutation_rejects_server_errors(parse, name, node, expected, error):
    result = parse({"data": {name: node}, **error})

    assert result["error"] == 1
    assert "success" not in result


@pytest.mark.parametrize(("parse", "name", "node", "expected"), MUTATIONS)
@pytest.mark.parametrize(
    "failure", [{"success": False}, {"error": "denied"}, {"status": "FAILED"}]
)
def test_mutation_rejects_conflicting_node(parse, name, node, expected, failure):
    result = parse({"data": {name: {**node, **failure}}})

    assert result["error"] == 1
    assert "success" not in result


@pytest.mark.parametrize(("parse", "name", "node", "expected"), MUTATIONS)
@pytest.mark.parametrize(
    "invalid", [None, {"error": "denied"}, {"success": "false"}, {"unrelated": 1}]
)
def test_mutation_requires_confirmation_at_expected_root(
    parse, name, node, expected, invalid
):
    result = parse({"data": {name: invalid, "unrelated": node}})

    assert result["error"] == 1
    assert "success" not in result


@pytest.mark.parametrize(("enabled", "opposite"), [(True, PRO_OFF), (False, PRO_ON)])
def test_professional_rejects_opposite_action(enabled, opposite):
    result = _professional._parse_response(
        {"data": {opposite: {"success": True}}}, enabled
    )

    assert result["error"] == 1


@pytest.mark.parametrize("value", [None, "   ", 0, True, {"id": "42"}])
def test_register_requires_profile_id(value):
    node = {"success": True, "profile": {"id": value}}

    result = _registerOnProfile._parse_response(
        {"data": {"additional_profile_create": node}}
    )

    assert result["error"] == 1


@pytest.mark.parametrize("url", [None, "   ", 42, {"url": POST_URL}])
def test_create_post_requires_url(url):
    payload = {"data": {"story_create": {"story": {"url": url}}}}

    assert _createPost._parse_result(payload)["error"] == 1


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("url", None),
        ("url", "   "),
        ("url", 42),
        ("id", None),
        ("id", "   "),
        ("id", False),
        ("id", ["42"]),
    ],
)
def test_marketplace_requires_url_and_id(field, value):
    story = {"url": LISTING_URL, "id": "42", field: value}
    payload = {"data": {"marketplace_listing_create": {"listing": {"story": story}}}}

    assert _marketplace._parse_create_result(payload)["error"] == 1
