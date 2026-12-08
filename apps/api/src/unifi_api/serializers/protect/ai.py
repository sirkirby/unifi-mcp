"""Protect AI policy serializers.

``protect_list_ai_policies`` returns a list of policy rows; ``protect_update_ai_policy`` returns the
preview or the applied-change dict. Both are small plain dicts, so they pass through.
"""

from unifi_api.serializers._base import RenderKind, Serializer, register_serializer


@register_serializer(tools={"protect_list_ai_policies": {"kind": RenderKind.DETAIL}})
class AiPolicyListSerializer(Serializer):
    @staticmethod
    def serialize(obj) -> dict:
        rows = list(obj) if isinstance(obj, (list, tuple)) else []
        return {"policies": rows, "count": len(rows)}


@register_serializer(tools={"protect_update_ai_policy": {"kind": RenderKind.DETAIL}})
class AiPolicyMutationAckSerializer(Serializer):
    @staticmethod
    def serialize(obj) -> dict:
        if isinstance(obj, dict):
            return obj
        if hasattr(obj, "model_dump"):
            return obj.model_dump()
        return {"result": str(obj)}
