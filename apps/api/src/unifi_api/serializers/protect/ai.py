"""Protect AI policy mutation-ack serializer.

``protect_update_ai_policy`` returns the preview or the applied-change dict, a small plain dict that
passes through. Reads use the Strawberry types in ``graphql/types/protect/ai.py``.
"""

from unifi_api.serializers._base import RenderKind, Serializer, register_serializer


@register_serializer(tools={"protect_update_ai_policy": {"kind": RenderKind.DETAIL}})
class AiPolicyMutationAckSerializer(Serializer):
    @staticmethod
    def serialize(obj) -> dict:
        if isinstance(obj, dict):
            return obj
        if hasattr(obj, "model_dump"):
            return obj.model_dump()
        return {"result": str(obj)}
