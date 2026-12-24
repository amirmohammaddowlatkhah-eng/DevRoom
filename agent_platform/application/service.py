"""Agent application service.

Owns conversation state, run orchestration, and event publication. It is
completely UI-agnostic: the Qt workspace subscribes to events and translates
them into widget updates, while this module stays unit-testable with plain
Python objects.

Threading model
---------------
* Public query/command methods are safe to call from any thread.
* ``submit_message`` records the user turn, emits ``RUN_STARTED`` on the
  calling thread, then runs the engine on a daemon worker thread.
* ``RUN_DELTA`` / ``RUN_FINISHED`` are emitted from the worker thread.
* At most one active run is allowed per conversation; different conversations
  may run concurrently.
"""
from __future__ import annotations

import copy
import logging
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from agent_platform.application.ports import (
    AgentEngine,
    AgentRequest,
    ConversationRepository,
    EngineInfo,
)
from agent_platform.domain.entities import (
    DEFAULT_CONVERSATION_TITLE,
    MAX_MESSAGE_CHARS,
    Conversation,
    ConversationSummary,
    Message,
    MessageRole,
    MessageStatus,
    RunRecord,
    RunStatus,
    derive_title,
    new_id,
    utc_now,
)
from agent_platform.domain.events import AgentEvent, AgentEventKind

logger = logging.getLogger(__name__)

EventListener = Callable[[AgentEvent], None]

_MAX_TITLE_LENGTH = 80
_DEFAULT_MAX_RUNS = 50


# ── Errors ───────────────────────────────────────────────────────────────
class AgentError(RuntimeError):
    """Base class for expected application-level failures."""


class ConversationNotFoundError(AgentError):
    """Raised when a command targets a conversation that does not exist."""


class AgentBusyError(AgentError):
    """Raised when a conversation already has an active run."""


class AgentValidationError(AgentError, ValueError):
    """Raised when user input violates a domain rule."""


class EmptyMessageError(AgentValidationError):
    """Raised when a message contains only whitespace."""


class MessageTooLongError(AgentValidationError):
    """Raised when a message exceeds the domain limit."""


# ── Internal run bookkeeping ─────────────────────────────────────────────
@dataclass
class _ActiveRun:
    conversation_id: str
    run_id: str
    assistant_message_id: str
    cancel: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None


# ── Service ──────────────────────────────────────────────────────────────
class AgentService:
    """Use cases for the standalone Agent workspace."""

    def __init__(
        self,
        repository: ConversationRepository,
        engine: AgentEngine,
        *,
        clock: Callable[[], datetime] = utc_now,
        max_runs_per_conversation: int = _DEFAULT_MAX_RUNS,
    ) -> None:
        self._repository = repository
        self._engine = engine
        self._clock = clock
        self._max_runs = max(1, int(max_runs_per_conversation))

        self._lock = threading.RLock()
        self._listeners: list[EventListener] = []
        self._active_runs: dict[str, _ActiveRun] = {}

        self._conversations: dict[str, Conversation] = {}
        for conversation in repository.load_all():
            self._conversations[conversation.id] = conversation
        self._recover_interrupted_runs()

    # ── Engine metadata ──────────────────────────────────────────────────
    @property
    def engine_info(self) -> EngineInfo:
        return self._engine.info

    # ── Event subscription ───────────────────────────────────────────────
    def add_listener(self, listener: EventListener) -> None:
        with self._lock:
            if listener not in self._listeners:
                self._listeners.append(listener)

    def remove_listener(self, listener: EventListener) -> None:
        with self._lock:
            if listener in self._listeners:
                self._listeners.remove(listener)

    def _notify(self, event: AgentEvent) -> None:
        with self._lock:
            listeners = tuple(self._listeners)
        for listener in listeners:
            try:
                listener(event)
            except Exception:  # noqa: BLE001 - a broken listener must not kill a run
                logger.exception("Agent event listener failed for %s", event.kind.value)

    # ── Queries ──────────────────────────────────────────────────────────
    def list_conversations(self) -> list[ConversationSummary]:
        """Return summaries ordered by pinned first, then most recent."""
        with self._lock:
            conversations = list(self._conversations.values())
            summaries = [
                conversation.to_summary(is_running=conversation.id in self._active_runs)
                for conversation in conversations
            ]
        summaries.sort(key=lambda s: s.updated_at, reverse=True)
        summaries.sort(key=lambda s: s.pinned, reverse=True)
        return summaries

    def get_conversation(self, conversation_id: str) -> Conversation | None:
        """Return a defensive copy so callers cannot mutate service state."""
        with self._lock:
            conversation = self._conversations.get(conversation_id)
            return copy.deepcopy(conversation) if conversation is not None else None

    def is_running(self, conversation_id: str) -> bool:
        with self._lock:
            return conversation_id in self._active_runs

    def active_run_id(self, conversation_id: str) -> str | None:
        with self._lock:
            active = self._active_runs.get(conversation_id)
            return active.run_id if active is not None else None

    # ── Conversation commands ────────────────────────────────────────────
    def create_conversation(
        self,
        title: str = DEFAULT_CONVERSATION_TITLE,
        *,
        workspace_path: str = "",
    ) -> Conversation:
        clean_title = self._clean_title(title) or DEFAULT_CONVERSATION_TITLE
        clean_workspace = self._clean_workspace(workspace_path, must_exist=False)
        conversation = Conversation.create(clean_title, workspace_path=clean_workspace, created_at=self._clock())
        with self._lock:
            self._conversations[conversation.id] = conversation
            self._save(conversation)
            snapshot = copy.deepcopy(conversation)
        self._notify(
            AgentEvent(
                kind=AgentEventKind.CONVERSATION_CREATED,
                conversation_id=conversation.id,
                title=conversation.title,
            )
        )
        return snapshot

    def rename_conversation(self, conversation_id: str, title: str) -> None:
        clean_title = self._clean_title(title)
        if not clean_title:
            raise AgentValidationError("A conversation title cannot be empty.")
        with self._lock:
            conversation = self._require(conversation_id)
            if conversation.title == clean_title:
                return
            conversation.title = clean_title
            conversation.touch(self._clock())
            self._save(conversation)
        self._notify(
            AgentEvent(
                kind=AgentEventKind.CONVERSATION_UPDATED,
                conversation_id=conversation_id,
                title=clean_title,
            )
        )

    def set_pinned(self, conversation_id: str, pinned: bool) -> None:
        with self._lock:
            conversation = self._require(conversation_id)
            if conversation.pinned == bool(pinned):
                return
            conversation.pinned = bool(pinned)
            self._save(conversation)
        self._notify(
            AgentEvent(
                kind=AgentEventKind.CONVERSATION_UPDATED,
                conversation_id=conversation_id,
                title=conversation.title,
            )
        )

    def set_workspace(self, conversation_id: str, workspace_path: str) -> None:
        clean_workspace = self._clean_workspace(workspace_path, must_exist=True)
        with self._lock:
            conversation = self._require(conversation_id)
            if conversation.workspace_path == clean_workspace:
                return
            conversation.workspace_path = clean_workspace
            conversation.touch(self._clock())
            self._save(conversation)
        self._notify(
            AgentEvent(
                kind=AgentEventKind.CONVERSATION_UPDATED,
                conversation_id=conversation_id,
                title=conversation.title,
            )
        )

    def delete_conversation(self, conversation_id: str) -> bool:
        with self._lock:
            conversation = self._conversations.pop(conversation_id, None)
            if conversation is None:
                return False
            active = self._active_runs.get(conversation_id)
            if active is not None:
                active.cancel.set()
            try:
                self._repository.delete(conversation_id)
            except Exception:  # noqa: BLE001
                logger.exception("Could not delete conversation %s from storage", conversation_id)
        self._notify(
            AgentEvent(
                kind=AgentEventKind.CONVERSATION_DELETED,
                conversation_id=conversation_id,
            )
        )
        return True

    # ── Runs ─────────────────────────────────────────────────────────────
    def submit_message(
        self,
        conversation_id: str,
        text: str,
        *,
        engine_options: Mapping[str, Any] | None = None,
    ) -> str:
        """Persist a user message and start an assistant run.

        Returns the new run id. Raises :class:`AgentBusyError` if this
        conversation is already generating a response.
        """
        clean_text = (text or "").strip()
        if not clean_text:
            raise EmptyMessageError("Write a message before sending.")
        if len(clean_text) > MAX_MESSAGE_CHARS:
            raise MessageTooLongError(
                f"Messages are limited to {MAX_MESSAGE_CHARS:,} characters."
            )

        now = self._clock()
        info = self._engine.info
        run_id = new_id("run")

        with self._lock:
            conversation = self._require(conversation_id)
            if conversation_id in self._active_runs:
                raise AgentBusyError("This conversation already has an active run.")

            user_message = Message.create(MessageRole.USER, clean_text, created_at=now)
            assistant_message = Message.create(
                MessageRole.ASSISTANT,
                "",
                created_at=now,
                status=MessageStatus.STREAMING,
                run_id=run_id,
            )
            run = RunRecord(
                id=run_id,
                conversation_id=conversation_id,
                user_message_id=user_message.id,
                assistant_message_id=assistant_message.id,
                engine_id=info.id,
                engine_name=info.display_name,
                started_at=now,
            )

            history = tuple(copy.deepcopy(m) for m in conversation.messages)
            conversation.messages.extend([user_message, assistant_message])
            conversation.runs.append(run)
            if len(conversation.runs) > self._max_runs:
                del conversation.runs[: len(conversation.runs) - self._max_runs]
            if conversation.title.strip() in ("", DEFAULT_CONVERSATION_TITLE):
                conversation.title = derive_title(clean_text)
            conversation.touch(now)
            self._save(conversation)

            active = _ActiveRun(
                conversation_id=conversation_id,
                run_id=run_id,
                assistant_message_id=assistant_message.id,
            )
            self._active_runs[conversation_id] = active

            request = AgentRequest(
                run_id=run_id,
                conversation_id=conversation_id,
                messages=history + (copy.deepcopy(user_message),),
                workspace_path=conversation.workspace_path,
                engine_options=dict(engine_options or {}),
            )

        # Emit on the caller's thread before the worker starts so observers
        # always see RUN_STARTED before any RUN_DELTA.
        self._notify(
            AgentEvent(
                kind=AgentEventKind.RUN_STARTED,
                conversation_id=conversation_id,
                run_id=run_id,
                message_id=active.assistant_message_id,
                status=RunStatus.RUNNING.value,
            )
        )

        thread = threading.Thread(
            target=self._run_worker,
            args=(active, request),
            name=f"agent-run-{run_id[-6:]}",
            daemon=True,
        )
        active.thread = thread
        try:
            thread.start()
        except Exception as exc:  # noqa: BLE001 - e.g. cannot start new thread
            self._finalize_failed_start(active, str(exc))
            raise AgentError(f"Could not start the agent runtime: {exc}") from exc
        return run_id

    def cancel_run(self, conversation_id: str) -> bool:
        """Request cooperative cancellation. Returns True if a run was active."""
        with self._lock:
            active = self._active_runs.get(conversation_id)
            if active is None:
                return False
            active.cancel.set()
            return True

    def wait_for_idle(self, timeout: float = 5.0) -> bool:
        """Block until all active runs finish. Mainly useful for tests/shutdown."""
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            with self._lock:
                threads = [
                    active.thread
                    for active in self._active_runs.values()
                    if active.thread is not None and active.thread.is_alive()
                ]
            if not threads:
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            threads[0].join(timeout=min(0.05, remaining))

    def shutdown(self, timeout: float = 2.0) -> bool:
        """Cancel every active run and wait briefly for workers to exit."""
        with self._lock:
            for active in self._active_runs.values():
                active.cancel.set()
        return self.wait_for_idle(timeout=timeout)

    # ── Worker implementation ────────────────────────────────────────────
    def _run_worker(self, active: _ActiveRun, request: AgentRequest) -> None:
        conversation_id = active.conversation_id
        run_id = active.run_id
        assistant_id = active.assistant_message_id

        def stream(delta: str) -> None:
            if not delta or active.cancel.is_set():
                return
            with self._lock:
                conversation = self._conversations.get(conversation_id)
                if conversation is None or self._active_runs.get(conversation_id) is not active:
                    return
                message = conversation.message_by_id(assistant_id)
                if message is None or message.status is not MessageStatus.STREAMING:
                    return
                message.content += delta
            self._notify(
                AgentEvent(
                    kind=AgentEventKind.RUN_DELTA,
                    conversation_id=conversation_id,
                    run_id=run_id,
                    message_id=assistant_id,
                    delta=delta,
                )
            )

        status = RunStatus.SUCCEEDED
        error: str | None = None
        try:
            self._engine.generate(request, stream, active.cancel)
            if active.cancel.is_set():
                status = RunStatus.CANCELLED
        except Exception as exc:  # noqa: BLE001 - engine failures are data
            if active.cancel.is_set():
                status = RunStatus.CANCELLED
            else:
                status = RunStatus.FAILED
                error = str(exc).strip() or exc.__class__.__name__
                logger.exception("Agent engine failed for run %s", run_id)

        with self._lock:
            current = self._active_runs.get(conversation_id)
            if current is not active:
                return
            self._active_runs.pop(conversation_id, None)

            conversation = self._conversations.get(conversation_id)
            if conversation is None:
                # Deleted while running: nothing left to persist or announce.
                return
            now = self._clock()
            message = conversation.message_by_id(assistant_id)
            if message is not None:
                message.status = {
                    RunStatus.SUCCEEDED: MessageStatus.COMPLETE,
                    RunStatus.FAILED: MessageStatus.FAILED,
                    RunStatus.CANCELLED: MessageStatus.CANCELLED,
                }[status]
                message.error = error
            run = conversation.run_by_id(run_id)
            if run is not None:
                run.finish(status, at=now, error=error)
            conversation.touch(now)
            self._save(conversation)

        self._notify(
            AgentEvent(
                kind=AgentEventKind.RUN_FINISHED,
                conversation_id=conversation_id,
                run_id=run_id,
                message_id=assistant_id,
                status=status.value,
                error=error,
            )
        )

    def _finalize_failed_start(self, active: _ActiveRun, error: str) -> None:
        """Roll back cleanly if the worker thread could not be started."""
        with self._lock:
            if self._active_runs.get(active.conversation_id) is active:
                self._active_runs.pop(active.conversation_id, None)
            conversation = self._conversations.get(active.conversation_id)
            if conversation is None:
                return
            now = self._clock()
            message = conversation.message_by_id(active.assistant_message_id)
            if message is not None:
                message.status = MessageStatus.FAILED
                message.error = error
            run = conversation.run_by_id(active.run_id)
            if run is not None:
                run.finish(RunStatus.FAILED, at=now, error=error)
            self._save(conversation)
        self._notify(
            AgentEvent(
                kind=AgentEventKind.RUN_FINISHED,
                conversation_id=active.conversation_id,
                run_id=active.run_id,
                message_id=active.assistant_message_id,
                status=RunStatus.FAILED.value,
                error=error,
            )
        )

    # ── Recovery / helpers ───────────────────────────────────────────────
    def _recover_interrupted_runs(self) -> None:
        """Mark runs that were active when the app closed as cancelled."""
        now = self._clock()
        changed: list[Conversation] = []
        for conversation in self._conversations.values():
            touched = False
            for run in conversation.runs:
                if run.status is RunStatus.RUNNING:
                    run.finish(RunStatus.CANCELLED, at=now, error=None)
                    touched = True
            for message in conversation.messages:
                if message.status is MessageStatus.STREAMING:
                    message.status = MessageStatus.CANCELLED
                    touched = True
            if touched:
                changed.append(conversation)
        for conversation in changed:
            try:
                self._repository.save(conversation)
            except Exception:  # noqa: BLE001
                logger.exception("Could not persist recovered conversation %s", conversation.id)

    def _require(self, conversation_id: str) -> Conversation:
        conversation = self._conversations.get(conversation_id)
        if conversation is None:
            raise ConversationNotFoundError(f"Conversation not found: {conversation_id}")
        return conversation

    def _save(self, conversation: Conversation) -> None:
        try:
            self._repository.save(conversation)
        except Exception:  # noqa: BLE001 - keep the in-memory session usable
            logger.exception("Could not persist conversation %s", conversation.id)

    @staticmethod
    def _clean_title(title: str) -> str:
        collapsed = " ".join((title or "").split())
        return collapsed[:_MAX_TITLE_LENGTH].strip()

    @staticmethod
    def _clean_workspace(workspace_path: str, *, must_exist: bool) -> str:
        raw = (workspace_path or "").strip()
        if not raw:
            return ""
        path = Path(raw).expanduser()
        if must_exist:
            try:
                path = path.resolve()
            except OSError:
                pass
            if not path.exists() or not path.is_dir():
                raise AgentValidationError(f"Workspace folder does not exist: {raw}")
        return str(path)
