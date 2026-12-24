"""Real-time collaborative text editing via CRDT and QPlainTextEdit DocumentAdapter."""

from team.collaboration.crdt_engine import CrdtDocument, CrdtEngine
from team.collaboration.document_adapter import DocumentAdapter

__all__ = ["CrdtDocument", "CrdtEngine", "DocumentAdapter"]
