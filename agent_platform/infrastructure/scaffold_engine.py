"""Preview engine used until a real model runtime is connected.

It deliberately does not pretend to be an LLM. It exists to exercise the
complete run pipeline - persistence, streaming deltas, cancellation, run
history, and UI states - so a real :class:`AgentEngine` can be dropped in
without changing the UI or the service.
"""
from __future__ import annotations

import threading

from agent_platform.application.ports import AgentRequest, EngineInfo, StreamCallback


class ScaffoldEngine:
    """Deterministic, offline runtime that explains the current foundation."""

    _INFO = EngineInfo(
        id="foundation",
        display_name="Foundation runtime",
        description="Preview runtime. No language model is connected yet.",
        available=False,
        capabilities=("streaming", "run-history", "local-sessions"),
    )

    @property
    def info(self) -> EngineInfo:
        return self._INFO

    def generate(
        self,
        request: AgentRequest,
        stream: StreamCallback,
        cancel: threading.Event,
    ) -> None:
        prompt = ""
        for message in reversed(request.messages):
            if message.role.value == "user":
                prompt = " ".join(message.content.split())
                break
        excerpt = prompt if len(prompt) <= 140 else prompt[:139].rstrip() + "…"
        workspace_line = (
            f"- Workspace folder: `{request.workspace_path}`"
            if request.workspace_path
            else "- No workspace folder is linked to this conversation yet."
        )

        blocks = [
            "Your message was saved and the full run pipeline completed. "
            "This workspace is currently using the **Foundation runtime**, so no "
            "language model is connected yet.\n\n",
            "**What already works**\n"
            "- Conversations are stored locally and restored on launch.\n"
            "- Responses stream through the same event pipeline a real engine will use.\n"
            f"{workspace_line}\n"
            "- Every run is tracked in the **Activity** inspector with status and timing.\n\n",
            f"> You said: {excerpt}\n\n" if excerpt else "",
            "**Next step**\n"
            "Implement `AgentEngine.generate(request, stream, cancel)` for a model "
            "backend and pass it to `AgentService`. The workspace UI, history, and "
            "event flow stay exactly the same.",
        ]

        for block in blocks:
            if cancel.is_set():
                return
            if block:
                stream(block)
