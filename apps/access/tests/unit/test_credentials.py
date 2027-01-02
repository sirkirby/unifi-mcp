"""What the credential tools hide, and when a server shows it."""

from unittest.mock import AsyncMock, patch

import pytest

from unifi_core.redaction import REDACTED


@pytest.mark.asyncio
async def test_get_credential_redacts_by_default_and_allows_policy_disable(monkeypatch):
    secret = {"id": "cred-1", "type": "nfc", "user_id": "u1", "token": "AABBCCDD", "pin_code": "123456"}
    with patch("unifi_access_mcp.tools.credentials.credential_manager") as mock_mgr:
        mock_mgr.get_credential = AsyncMock(return_value=secret)

        from unifi_access_mcp.tools.credentials import access_get_credential

        default = await access_get_credential("cred-1")
        monkeypatch.setenv("UNIFI_ACCESS_REDACT_SENSITIVE_FIELDS", "false")
        raw = await access_get_credential("cred-1")

    assert default["data"]["token"] == REDACTED
    assert default["data"]["pin_code"] == REDACTED
    assert raw["data"]["token"] == "AABBCCDD"
    assert raw["data"]["pin_code"] == "123456"
