"""Deferred secrets must not execute providers or evaluate YAML secret interpolations."""

import logging
from unittest.mock import Mock

import pytest
from unifi_mcp_shared import bootstrap


@pytest.mark.parametrize("key", ["password", "api_key"])
def test_deferred_secret_never_calls_resolver_or_evaluates_yaml(tmp_path, monkeypatch, key):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(f'unifi:\n  host: "192.0.2.1"\n  {key}: "${{oc.env:NONEXISTENT_DEFERRED_SECRET}}"\n')
    monkeypatch.setenv("CONFIG_PATH", str(cfg))
    resolver = Mock(return_value=None)
    monkeypatch.setattr(bootstrap, "resolve_env", resolver)
    loaded = bootstrap.load_server_config(
        package_name="unused",
        env_prefix="NETWORK",
        keys=("host", key),
        deferred_keys=(key,),
        logger=logging.getLogger(__name__),
    )
    assert loaded.unifi[key] == ""
    assert resolver.call_count == 2
    assert [call.args for call in resolver.call_args_list] == [("host",), ("host",)]


@pytest.mark.parametrize("keys", [("host",), ("typo",)])
def test_only_configured_secrets_can_be_deferred(keys):
    with pytest.raises(ValueError, match="Only configured"):
        bootstrap.load_server_config(
            package_name="unused",
            env_prefix="NETWORK",
            deferred_keys=keys,
            logger=logging.getLogger(__name__),
        )
