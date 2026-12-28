"""Versioned history. Workflow status references are observations only."""
from dataclasses import dataclass, replace
from math import isfinite
from threading import Lock
from time import monotonic
from typing import Callable, Protocol

from .identity import Identity, _principal


class ConversationConflict(Exception):
    """Reload the authorized history before deciding whether to retry."""


@dataclass(frozen=True)
class EvidenceRef:
    """A pointer to the version of a source that a message relies on. It holds no content."""
    source_id: str
    version: str


@dataclass(frozen=True)
class WorkflowRef:
    """A pointer to a workflow and the status it had when the message was written. Not a proof of its present
    state."""
    workflow_id: str
    status: str


@dataclass(frozen=True)
class ConversationMessage:
    """One message of a conversation, with a stable id and references to its evidence and workflow."""
    message_id: str
    text: str
    evidence: tuple[EvidenceRef, ...] = ()
    workflow: WorkflowRef | None = None


@dataclass(frozen=True)
class Conversation:
    """A snapshot of the history: its messages and the version to use for the next append."""
    version: int = 0
    messages: tuple[ConversationMessage, ...] = ()


class ConversationStore(Protocol):
    """Port: conversation histories, each for its participants only. Test an adapter with
    e2a.port_contract.check_conversation_store."""

    def create(self, identity: Identity, conversation_id: str, *, participants: frozenset[str]) -> Conversation:
        """Start an empty history. The caller becomes its owner and must be one of the participants."""
        ...
    def load(self, identity: Identity, conversation_id: str) -> Conversation:
        """The current history. PermissionError when it does not exist or the caller is no participant."""
        ...
    def compare_and_append(self, identity: Identity, conversation_id: str, expected_version: int,
                           message: ConversationMessage) -> Conversation:
        """Append a message if the history still has the expected version, else raise ConversationConflict."""
        ...
    def delete(self, identity: Identity, conversation_id: str, expected_version: int) -> None:
        """Delete the history. Only its owner may do so, and only with the current version."""
        ...


def _id(value):
    if type(value) is not str or not value.strip() or len(value) > 256:
        raise ValueError('invalid reference')
    return value


class InMemoryConversationStore:
    """Trusted provisioning supplies participants and a mandatory application redactor."""
    def __init__(self, *, retention_seconds: float, redact: Callable[[str], str], clock=monotonic):
        if not isfinite(retention_seconds) or retention_seconds <= 0 or not callable(redact):
            raise ValueError('finite retention and redaction required')
        self._ttl, self._redact, self._clock = retention_seconds, redact, clock
        self._lock = Lock()
        self._records = {}

    def _purge(self):
        now = self._clock()
        for key in [k for k, record in self._records.items() if record[0] <= now]:
            del self._records[key]

    def purge_expired(self):
        """Remove every history whose retention time has passed. Call it on a timer when the store is idle."""
        with self._lock:
            self._purge()

    def create(self, identity, conversation_id, *, participants):
        """Start an empty history that expires after the retention time. ConversationConflict when the id exists."""
        tenant, actor = _principal(identity)
        key = tenant, _id(conversation_id)
        if not isinstance(participants, (set, frozenset)):
            raise ValueError('explicit participant set required')
        acl = frozenset(_id(p) for p in participants)
        if actor not in acl:
            raise PermissionError('owner must participate')
        with self._lock:
            self._purge()
            if key in self._records:
                raise ConversationConflict('already exists')
            history = Conversation()
            self._records[key] = self._clock() + self._ttl, actor, acl, history
            return history

    def _access(self, identity, conversation_id):
        tenant, actor = _principal(identity)
        key = tenant, _id(conversation_id)
        self._purge()
        record = self._records.get(key)
        if record is None or actor not in record[2]:
            raise PermissionError('conversation unavailable')
        return key, record

    def load(self, identity, conversation_id):
        """The current history. PermissionError when it does not exist, has expired, or the caller is no
        participant."""
        with self._lock:
            return self._access(identity, conversation_id)[1][3]

    def compare_and_append(self, identity, conversation_id, expected_version, message):
        """Append the redacted message if the version is still the expected one and the message id is new, else
        raise ConversationConflict."""
        if type(message) is not ConversationMessage or type(message.text) is not str:
            raise ValueError('invalid message')
        _id(message.message_id)
        evidence = tuple(message.evidence)
        for ref in evidence:
            if type(ref) is not EvidenceRef:
                raise ValueError('invalid evidence')
            _id(ref.source_id)
            _id(ref.version)
        if message.workflow is not None:
            if type(message.workflow) is not WorkflowRef:
                raise ValueError('invalid workflow')
            _id(message.workflow.workflow_id)
            _id(message.workflow.status)
        original = self.load(identity, conversation_id)
        if type(expected_version) is not int or expected_version != original.version:
            raise ConversationConflict('stale version')
        text = self._redact(message.text)
        if type(text) is not str:
            raise ValueError('redaction failed')
        clean = replace(message, text=text, evidence=evidence)
        with self._lock:
            key, (expires, owner, acl, history) = self._access(identity, conversation_id)
            if (history is not original
                    or any(m.message_id == clean.message_id for m in history.messages)):
                raise ConversationConflict('version or message conflict')
            updated = Conversation(history.version + 1, history.messages + (clean,))
            self._records[key] = expires, owner, acl, updated
            return updated

    def delete(self, identity, conversation_id, expected_version):
        """Delete the history. Only its owner may do so, and only with the current version."""
        with self._lock:
            key, (_, owner, _, history) = self._access(identity, conversation_id)
            if identity.subject != owner:
                raise PermissionError('owner required')
            if type(expected_version) is not int or history.version != expected_version:
                raise ConversationConflict('version conflict')
            del self._records[key]
