"""A slow chat request must not stall other requests on the event loop."""

import asyncio
import time
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from fastapi import FastAPI

from backend.api.routers import chat as chat_router
from backend.api.routers import conversations as conversations_router
from backend.auth.dependencies import get_current_user

SLOW = 1.5


def _slow_graph():
    """Building the graph is slow too: LangGraph compiles it on each request."""
    time.sleep(SLOW / 2)
    graph = MagicMock()

    def invoke(state, config):
        time.sleep(SLOW)
        return {"route": "execution_plan", "final_response": "done"}

    def stream(state, config):
        time.sleep(SLOW)
        yield {"responder": {"final_response": "done"}}

    graph.invoke.side_effect = invoke
    graph.stream.side_effect = stream
    return graph


def _app():
    app = FastAPI()
    app.include_router(chat_router.router, prefix="/api")
    app.include_router(conversations_router.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: {"id": "user-a", "username": "alice"}

    @app.get("/ping")
    async def ping():
        return {"ok": True}

    return app


async def _ping_while(path):
    mem0 = MagicMock(search=AsyncMock(return_value=""), add_turn=AsyncMock())
    with patch.object(chat_router, "create_multi_agent_graph", side_effect=_slow_graph), \
         patch.object(chat_router, "Mem0Client", return_value=mem0), \
         patch.object(chat_router, "ConversationStore"):
        transport = httpx.ASGITransport(app=_app())
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            start = time.perf_counter()
            slow = asyncio.create_task(client.post(path, data={"message": "hi"}))
            await asyncio.sleep(0.2)
            pong = await client.get("/ping")
            ping_seconds = time.perf_counter() - start
            response = await slow
    return pong, ping_seconds, response


def test_chat_does_not_block_other_requests():
    pong, ping_seconds, response = asyncio.run(_ping_while("/api/chat"))

    assert pong.status_code == 200
    assert ping_seconds < SLOW / 2
    assert response.status_code == 200


def test_chat_stream_does_not_block_other_requests():
    pong, ping_seconds, response = asyncio.run(_ping_while("/api/chat/stream"))

    assert pong.status_code == 200
    assert ping_seconds < SLOW / 2
    assert response.status_code == 200


def test_sync_route_handlers_run_off_the_event_loop():
    """Routers with blocking work and no awaits use plain def handlers.

    The chat routes stay async: they await Mem0 and uploads and move their
    blocking calls to the threadpool themselves.
    """
    import inspect

    from fastapi.routing import APIRoute

    from backend.api.routes import router

    blocking_async = [
        r.path for r in router.routes
        if isinstance(r, APIRoute)
        and inspect.iscoroutinefunction(r.endpoint)
        and r.path not in ("/chat", "/chat/stream")
    ]

    assert blocking_async == []


def test_concurrent_first_requests_build_one_workflow_manager():
    from concurrent.futures import ThreadPoolExecutor

    from backend.api.routers import workflows as workflows_router
    from backend.services import workflow_manager

    def slow_manager():
        time.sleep(0.2)
        return MagicMock()

    with patch.object(workflow_manager, "_shared_manager", None),          patch.object(workflow_manager, "WorkflowManager", side_effect=slow_manager) as cls:
        with ThreadPoolExecutor(max_workers=4) as pool:
            managers = list(pool.map(lambda _: workflows_router.get_workflow_manager(), range(4)))

    assert cls.call_count == 1
    assert all(m is managers[0] for m in managers)
