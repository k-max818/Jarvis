"""Optional route that lets the phone app use Jarvis Desktop's brain on this laptop.

``POST /v1/jarvis/chat`` takes and returns the same shape as
``/v1/chat/completions``, but answers through ``desktop_agent/brain.py``: the
shared memory, read-only laptop actions (open, find, summarize) and screen
questions, then plain chat. It is under ``/v1``, so the API key is required.

Enabled only when ``JARVIS_DESKTOP_AGENT`` names the ``desktop_agent`` folder
(``deploy/windows/jarvis-phone-server.ps1`` sets it). Actions open windows on the
laptop's desktop, so the server must run in the signed-in user's session.
"""

from __future__ import annotations

import logging
import os
import sys
import threading
import time
from typing import Any

from fastapi import APIRouter, FastAPI, Request
from starlette.concurrency import run_in_threadpool

logger = logging.getLogger(__name__)
router = APIRouter()
_brain: Any = None
_lock = threading.Lock()


def _get_brain(request: Request, model: str) -> Any:
    global _brain
    with _lock:
        if _brain is None:
            from brain import Brain  # desktop_agent/brain.py, on sys.path via include()

            port = request.scope["server"][1]
            # Chat goes back through this server over loopback, like Jarvis Desktop does.
            _brain = Brain(f"http://127.0.0.1:{port}", os.environ.get("OPENJARVIS_API_KEY", ""), model)
        return _brain


@router.post("/v1/jarvis/chat")
async def jarvis_chat(body: dict, request: Request) -> dict:
    # The laptop picks the model (jarvis-phone-server.ps1 -Model), not the phone's saved setting.
    model = os.environ.get("JARVIS_MODEL") or body.get("model") or "qwen3-vl:4b-instruct"
    messages = [
        {"role": m["role"], "content": str(m.get("content") or "")}
        for m in body.get("messages", [])
        if m.get("role") in ("user", "assistant")
    ]
    reply = ""
    if messages and messages[-1]["role"] == "user":
        brain = _get_brain(request, model)
        # Sync and slow (actions, model calls): run off the event loop so the
        # loopback chat request it makes can still be served.
        reply = await run_in_threadpool(brain.respond, messages[-1]["content"], messages[:-1])
    return {
        "id": f"jarvis-{int(time.time() * 1000)}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [{"index": 0, "message": {"role": "assistant", "content": reply}, "finish_reason": "stop"}],
    }


def include(app: FastAPI) -> None:
    agent_dir = os.environ.get("JARVIS_DESKTOP_AGENT", "")
    if not agent_dir:
        return
    if not os.path.isfile(os.path.join(agent_dir, "brain.py")):
        logger.warning("JARVIS_DESKTOP_AGENT=%s has no brain.py; phone laptop control is off", agent_dir)
        return
    sys.path.insert(0, agent_dir)
    app.include_router(router)
    logger.info("Phone laptop control enabled at /v1/jarvis/chat")
