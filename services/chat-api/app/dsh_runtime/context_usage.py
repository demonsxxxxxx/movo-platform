"""Read native context measurements through the existing conversation binding."""

from typing import Any

from app.dsh_runtime import node_identity as node
from app.dsh_runtime.errors import DshRuntimeError


class ContextUsageReader:
    def __init__(self, *, bindings, coordinator, gateway) -> None:
        self._bindings = bindings
        self._coordinator = coordinator
        self._gateway = gateway

    async def read(self, conversation_id: str, *, tenant_id: str, user_id: str) -> dict[str, Any]:
        binding = await self._bindings.current(conversation_id, tenant_id=tenant_id, user_id=user_id)
        if not binding:
            return {"available": False, "reason": "no_runtime_session"}
        if node.MULTI_NODE and binding.get("home_node") != node.NODE_ID:
            return {"available": False, "reason": "foreign_runtime_session"}
        try:
            usage = await self._gateway.context_usage(str(binding["kernel_session_id"]))
        except DshRuntimeError:
            return {"available": False, "reason": "runtime_unavailable"}
        current = await self._bindings.current(conversation_id, tenant_id=tenant_id, user_id=user_id)
        if not current or current["binding_id"] != binding["binding_id"]:
            return {"available": False, "reason": "binding_changed"}
        return {**usage, "modelInstanceId": str(binding.get("model_instance_id") or "")}
