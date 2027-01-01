"""Inputs for the cloud connection, whose key may stay in the vault."""

from typing import Self

from pydantic import Field, SecretStr, field_validator, model_validator
from unifi_core.sitemanager.models import connections

_ADDRESS = "Where the key is in 1Password (op://vault/item/field), instead of the key."


class SiteManagerConnectionCreate(connections.SiteManagerConnectionCreate):
    # Defaults permit omission; validators reject explicit nulls.
    site_manager_api_key: SecretStr = Field(default=None, repr=False)  # type: ignore[assignment]
    site_manager_api_key_ref: str = Field(default=None, repr=False, description=_ADDRESS)  # type: ignore[assignment]

    @field_validator("site_manager_api_key_ref")
    @classmethod
    def _valid_address(cls, value: str) -> str:
        return _address(value)

    @model_validator(mode="after")
    def _one_key(self) -> Self:
        if len(_KEYS & self.model_fields_set) != 1:
            raise ValueError("Provide either site_manager_api_key or site_manager_api_key_ref")
        return self


class SiteManagerConnectionPatch(connections.SiteManagerConnectionPatch):
    site_manager_api_key_ref: str = Field(default=None, repr=False, description=_ADDRESS)  # type: ignore[assignment]

    @field_validator("site_manager_api_key_ref")
    @classmethod
    def _valid_address(cls, value: str) -> str:
        return _address(value)

    @model_validator(mode="after")
    def _one_key(self) -> Self:
        if self.model_fields_set >= _KEYS:
            raise ValueError("Provide either site_manager_api_key or site_manager_api_key_ref, not both")
        return self


_KEYS = {"site_manager_api_key", "site_manager_api_key_ref"}


def _address(value: str) -> str:
    if not value.strip():
        raise ValueError("Provide where the Site Manager API key is in 1Password")
    return value.strip()
