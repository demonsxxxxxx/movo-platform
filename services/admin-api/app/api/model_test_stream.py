"""Admin model test SSE response. A preview must never affect saved model health."""
import asyncio
import json

from starlette.responses import StreamingResponse

from app.api.error_locale import localize_detail
from app.repositories.model_repository import update_instance_health
from app.services.model_connectivity import backend_model_test_events, next_event


def model_test_stream(
    instance_id: str, main_id: str, prompt: str, language: str | None, *, preview: dict | None,
) -> StreamingResponse:
    async def event_stream():
        final_text = ""
        if preview is None:
            await update_instance_health(instance_id, main_id, "unknown", "")
        yield _sse({"type": "start", "message": localize_detail("正在连接 backend 模型运行时...", 200, language)})
        iterator = backend_model_test_events(instance_id, main_id, prompt, preview=preview)
        while True:
            has_event, event = await asyncio.to_thread(next_event, iterator)
            if not has_event:
                break
            if event["type"] == "delta":
                final_text += str(event.get("content") or "")
            if event["type"] == "error":
                if preview is None:
                    await update_instance_health(instance_id, main_id, "failed", str(event.get("message") or ""))
                if isinstance(event.get("message"), str):
                    event = {**event, "message": localize_detail(event["message"], 400, language)}
                yield _sse(event)
                return
            yield _sse(event)
        if preview is None:
            await update_instance_health(instance_id, main_id, "healthy", "")
        yield _sse({"type": "done", "message": final_text or localize_detail("模型连接测试成功。", 200, language)})

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


def _sse(event: dict[str, object] | None) -> str:
    return f"data: {json.dumps(event or {}, ensure_ascii=False)}\n\n"
