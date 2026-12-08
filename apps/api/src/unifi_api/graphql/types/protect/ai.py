"""Strawberry types for Protect AI device, AI feature-setting and AI policy reads.

Wrapper-dict pass-through, like ``ViewerList``: the manager returns pydantic
models (or a list of them) and the action endpoint renders the whole wrapper.
Null fields are kept: a null connection status or camera scope means Protect
did not report it, which is different from false or empty.
"""

from __future__ import annotations

from typing import Any

import strawberry


def _dump(obj: Any) -> Any:
    return obj.model_dump() if hasattr(obj, "model_dump") else obj


@strawberry.type(description="Wrapper for protect_list_ai_devices — {devices, count}.")
class AiDeviceList:
    devices: strawberry.scalars.JSON | None  # type: ignore[name-defined]
    count: int | None

    _raw: strawberry.Private[dict[str, Any] | None] = None
    _fallback: strawberry.Private[str | None] = None

    @classmethod
    def render_hint(cls, kind: str) -> dict:
        return {"kind": kind}

    @classmethod
    def from_manager_output(cls, obj: Any) -> "AiDeviceList":
        if isinstance(obj, list):
            rows = [_dump(d) for d in obj]
            wrapper = {"devices": rows, "count": len(rows)}
        elif isinstance(obj, dict) or hasattr(obj, "model_dump"):
            wrapper = _dump(obj)
            wrapper.setdefault("devices", [])
            wrapper.setdefault("count", len(wrapper["devices"]))
        else:
            inst = cls(devices=None, count=None)
            inst._fallback = str(obj)
            return inst
        inst = cls(devices=wrapper["devices"], count=wrapper["count"])
        inst._raw = wrapper
        return inst

    def to_dict(self) -> dict:
        if self._raw is not None:
            return self._raw
        if self._fallback is not None:
            return {"result": self._fallback}
        return {}


@strawberry.type(description="Result of protect_get_ai_settings — AI feature switches and camera scope.")
class AiSettings:
    features: strawberry.scalars.JSON | None  # type: ignore[name-defined]
    smart_detection: strawberry.scalars.JSON | None  # type: ignore[name-defined]
    ai_reporting_enabled: bool | None

    _raw: strawberry.Private[dict[str, Any] | None] = None
    _fallback: strawberry.Private[str | None] = None

    @classmethod
    def render_hint(cls, kind: str) -> dict:
        return {"kind": kind}

    @classmethod
    def from_manager_output(cls, obj: Any) -> "AiSettings":
        if isinstance(obj, dict) or hasattr(obj, "model_dump"):
            raw = _dump(obj)
            inst = cls(
                features=raw.get("features") or [],
                smart_detection=raw.get("smart_detection"),
                ai_reporting_enabled=raw.get("ai_reporting_enabled"),
            )
            inst._raw = raw
            return inst
        inst = cls(features=None, smart_detection=None, ai_reporting_enabled=None)
        inst._fallback = str(obj)
        return inst

    def to_dict(self) -> dict:
        if self._raw is not None:
            return self._raw
        if self._fallback is not None:
            return {"result": self._fallback}
        return {}


@strawberry.type(description="Wrapper for protect_list_ai_policies — {policies, count}.")
class AiPolicyList:
    policies: strawberry.scalars.JSON | None  # type: ignore[name-defined]
    count: int | None

    _raw: strawberry.Private[dict[str, Any] | None] = None
    _fallback: strawberry.Private[str | None] = None

    @classmethod
    def render_hint(cls, kind: str) -> dict:
        return {"kind": kind}

    @classmethod
    def from_manager_output(cls, obj: Any) -> "AiPolicyList":
        if isinstance(obj, list):
            rows = [_dump(p) for p in obj]
            wrapper = {"policies": rows, "count": len(rows)}
        elif isinstance(obj, dict) or hasattr(obj, "model_dump"):
            wrapper = _dump(obj)
            wrapper.setdefault("policies", [])
            wrapper.setdefault("count", len(wrapper["policies"]))
        else:
            inst = cls(policies=None, count=None)
            inst._fallback = str(obj)
            return inst
        inst = cls(policies=wrapper["policies"], count=wrapper["count"])
        inst._raw = wrapper
        return inst

    def to_dict(self) -> dict:
        if self._raw is not None:
            return self._raw
        if self._fallback is not None:
            return {"result": self._fallback}
        return {}
