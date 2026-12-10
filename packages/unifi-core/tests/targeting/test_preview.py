"""Preview tokens bind the tool, arguments, target and caller."""

from __future__ import annotations

import pytest
from unifi_core.targeting import PreviewTokenStore, Target, request_digest

HOME = Target(console="home", site="default")
OFFICE = Target(console="office", site="default")


class TestRequestDigest:
    def test_target_is_bound(self):
        args = {"network_id": "abc", "name": "IoT"}
        assert request_digest("update_network", args, target=HOME) != request_digest(
            "update_network", args, target=OFFICE
        )

    def test_site_is_bound(self):
        args = {"network_id": "abc"}
        assert request_digest("t", args, target=HOME) != request_digest(
            "t", args, target=Target(console="home", site="lab")
        )

    def test_principal_is_bound(self):
        assert request_digest("t", {}, target=HOME, principal="key-a") != request_digest(
            "t", {}, target=HOME, principal="key-b"
        )

    def test_steering_arguments_are_ignored(self):
        base = request_digest("t", {"x": 1}, target=HOME)
        assert (
            request_digest("t", {"x": 1, "confirm": True, "preview_token": "abc", "console": "home"}, target=HOME)
            == base
        )

    def test_argument_order_does_not_matter(self):
        assert request_digest("t", {"a": 1, "b": 2}, target=None) == request_digest("t", {"b": 2, "a": 1}, target=None)

    def test_console_argument_without_a_target_is_refused(self):
        with pytest.raises(ValueError, match="resolved target"):
            request_digest("t", {"console": "home"}, target=None)

    def test_untargeted_and_targeted_differ(self):
        assert request_digest("t", {}, target=None) != request_digest("t", {}, target=HOME)

    def test_target_must_be_stated(self):
        with pytest.raises(TypeError):
            request_digest("t", {})

    def test_target_must_be_resolved(self):
        with pytest.raises(ValueError):
            request_digest("t", {}, target=("home", "default"))

    @pytest.mark.parametrize(
        ("left", "right"),
        [({"x": {1, 2}}, {"x": "{1, 2}"}), ({"x": b"a"}, {"x": "b'a'"}), ({"x": {1: 2}}, {"x": {"1": 2}})],
    )
    def test_values_that_are_not_plain_json_are_refused(self, left, right):
        with pytest.raises(ValueError):
            request_digest("t", left, target=HOME)
        request_digest("t", right, target=HOME)

    def test_top_level_names_must_be_text(self):
        with pytest.raises(ValueError):
            request_digest("t", {1: "a"}, target=HOME)

    def test_nan_is_refused(self):
        with pytest.raises(ValueError):
            request_digest("t", {"x": float("nan")}, target=HOME)

    def test_pydantic_model_is_dumped_as_json(self):
        from pydantic import BaseModel

        class Change(BaseModel):
            name: str

        assert request_digest("t", {"c": Change(name="a")}, target=HOME) == request_digest(
            "t", {"c": {"name": "a"}}, target=HOME
        )


class TestPreviewTokenStore:
    def test_token_redeems_once_for_its_own_request(self):
        store = PreviewTokenStore(300)
        digest = request_digest("t", {"x": 1}, target=HOME)
        token = store.issue(digest)
        assert store.redeem(token, digest) is None
        assert store.redeem(token, digest) == "it is unknown or was already used"

    def test_token_for_one_console_fails_on_another_and_is_spent(self):
        store = PreviewTokenStore(300)
        token = store.issue(request_digest("t", {"x": 1}, target=HOME))
        reason = store.redeem(token, request_digest("t", {"x": 1}, target=OFFICE))
        assert reason is not None and "console" in reason
        assert store.redeem(token, request_digest("t", {"x": 1}, target=HOME)) is not None

    def test_token_expires(self):
        now = [0.0]
        store = PreviewTokenStore(10, clock=lambda: now[0])
        token = store.issue("d")
        now[0] = 10.0
        assert store.redeem(token, "d") == "it has expired"

    def test_missing_token(self):
        assert PreviewTokenStore(10).redeem(None, "d") == "no token was sent"

    def test_store_is_bounded(self):
        store = PreviewTokenStore(300, max_tokens=2)
        first = store.issue("a")
        store.issue("b")
        store.issue("c")
        assert len(store) == 2
        assert store.redeem(first, "a") == "it is unknown or was already used"

    def test_ttl_must_be_positive(self):
        with pytest.raises(ValueError):
            PreviewTokenStore(0)
