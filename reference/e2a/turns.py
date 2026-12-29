"""One chat turn around a workflow, and the window of history a model gets (v1.27.0).

run_turn() reserves the turn in the ConversationStore before any model is called, so two requests, two instances or
a retry never run the same turn twice. A turn takes two entries: the reservation and the result.
"""
import copy
import hashlib
import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from .config import resolve_config
from .conversation import (Conversation, ConversationConflict, ConversationMessage, ConversationStore, EvidenceRef,
                           WorkflowRef, _id)
from .identity import Identity, _principal
from .llm_types import estimate_message_tokens
from .ports import BaseMemoryManager

_OPEN = 'pending:'


class SlidingWindowMemory(BaseMemoryManager):
    """Keeps the newest turns whole and drops older ones. A turn starts at a user message, so a tool call always
    keeps its results. The one setting is `memory_window_turns` (config or MEMORY_WINDOW_TURNS, default 10)."""

    def prune(self, message_history: list, max_tokens: Optional[int] = None,
              config: Dict[str, Any] = None, **kwargs) -> list:
        """The system messages and the last `memory_window_turns` turns. With max_tokens, fewer turns when they do
        not fit; the system messages count too, and are always kept."""
        window = int(resolve_config('memory_window_turns', config, kwargs))
        if window < 0:
            raise ValueError('memory_window_turns must be 0 or more')
        system = [m for m in message_history if m.get('role') == 'system']
        turns: List[list] = []
        for message in message_history:
            if message.get('role') == 'system':
                continue
            if message.get('role') == 'user' or not turns:
                turns.append([])
            turns[-1].append(message)
        left = None if max_tokens is None else max_tokens - sum(map(estimate_message_tokens, system))
        kept: List[list] = []
        for turn in reversed(turns[-window:] if window else []):
            if left is not None:
                left -= sum(map(estimate_message_tokens, turn))
                if left < 0:
                    break
            kept.insert(0, turn)
        return system + [m for turn in kept for m in turn]


@dataclass(frozen=True)
class TurnAnswer:
    """What the work of a turn returns: the answer, and optionally the tool messages before it, the evidence, and
    the workflow it started. remember=False keeps the text out of later turns, for example for a refused question."""
    text: str
    messages: Tuple[Mapping[str, Any], ...] = ()
    evidence: Tuple[EvidenceRef, ...] = ()
    workflow: Optional[WorkflowRef] = None
    remember: bool = True

    def __post_init__(self):
        if not isinstance(self.text, str) or not all(isinstance(r, EvidenceRef) for r in self.evidence) or not (
                self.workflow is None or isinstance(self.workflow, WorkflowRef)):
            raise TypeError('a TurnAnswer holds a text, EvidenceRefs and at most one WorkflowRef')
        object.__setattr__(self, 'messages', tuple(self.messages))
        object.__setattr__(self, 'evidence', tuple(self.evidence))

    @classmethod
    def from_state(cls, state: Mapping[str, Any], text: Optional[str] = None,
                   messages: Sequence[Mapping[str, Any]] = (), evidence: Sequence[EvidenceRef] = ()) -> 'TurnAnswer':
        """The answer from the state that BaseWorkflow.execute() returned. A workflow that waits for an approval is
        linked by its checkpoint. A refused or failed run is not remembered as dialogue."""
        response = state.get('response')
        if text is None:
            text = str(response.get('text', '') if isinstance(response, Mapping) else response or '')
        workflow = None
        if state.get('checkpoint_id'):
            workflow = WorkflowRef(state['checkpoint_id'], str(state.get('status') or 'UNKNOWN'))
        good = not (state.get('refusal') or state.get('failure') or state.get('failed_keys'))
        return cls(text, tuple(messages), tuple(evidence), workflow, remember=good)


@dataclass(frozen=True)
class TurnResult:
    """The result of run_turn(). status:

    DONE        the work ran now; `answer` holds its answer.
    REPEATED    this turn is closed already; nothing ran. `entry` is what the store kept, redacted. Its status says
                how the turn ended: DONE, FAILED or ABANDONED.
    UNRESOLVED  this turn is reserved but has no result: it still runs elsewhere, or its process stopped. Nothing
                ran. Check the workflow, then free the conversation with abandon_turn().

    `remembered` is False when the turn was closed without its dialogue."""
    status: str
    turn_id: str
    version: int
    answer: Optional[TurnAnswer] = None
    entry: Optional[ConversationMessage] = None
    remembered: bool = False


def open_turn(history: Conversation) -> Optional[str]:
    """The id of the turn that is reserved and has no result yet, or None."""
    ids = {m.message_id for m in history.messages}
    return next((m.message_id[len(_OPEN):] for m in reversed(history.messages)
                 if m.message_id.startswith(_OPEN) and m.message_id[len(_OPEN):] not in ids), None)


def history_messages(history: Conversation,
                     visible: Optional[Callable[[ConversationMessage], bool]] = None) -> List[Dict[str, Any]]:
    """The stored dialogue as canonical messages, a copy. Entries without a `turn` (reservations, failed turns,
    plain text entries) are left out, and those for which visible(entry) is not True: check there that the reader
    may still see the evidence."""
    return [copy.deepcopy(m) for entry in history.messages
            if entry.turn and entry.turn[0]['content'] and (visible is None or visible(entry) is True)
            for m in entry.turn]


def turn_key(identity: Identity, conversation_id: str, turn_id: str) -> str:
    """The idempotency key of a turn: the same turn gets the same key on every instance."""
    tenant, _ = _principal(identity)
    text = json.dumps([tenant, _id(conversation_id), _id(turn_id)])
    return 'turn:' + hashlib.sha256(text.encode()).hexdigest()


def _close(store, identity, conversation_id, version, entry) -> Conversation:
    """Append the result of the reserved turn. Nobody else writes while a turn is open, so a conflict at an
    unchanged version is a passing one of the database, and the append is tried again."""
    for left in (2, 1, 0):
        try:
            return store.compare_and_append(identity, conversation_id, version, entry)
        except ConversationConflict:
            if not left or store.load(identity, conversation_id).version != version:
                raise
            time.sleep(0.05)
    raise AssertionError('unreachable')


def run_turn(store: ConversationStore, identity: Identity, conversation_id: str, turn_id: str, question: str,
             work: Callable[[List[Dict[str, Any]], str], TurnAnswer], *, expected_version: Optional[int] = None,
             memory: Optional[BaseMemoryManager] = None, max_tokens: Optional[int] = None,
             visible: Optional[Callable[[ConversationMessage], bool]] = None,
             config: Dict[str, Any] = None) -> TurnResult:
    """Run one chat turn at most once.

    turn_id is the client's id of this question, new for every question and the same for a retry. The turn is
    reserved first; ConversationConflict when another turn is open or the history has moved. Then
    work(history, key) runs: `history` is the window of earlier turns without this question, `key` the idempotency
    key to pass to BaseWorkflow.execute(). Its answer is stored as one entry.

    An exception in the work closes the turn as FAILED and is raised again; use a new turn_id to ask again. A
    process that stops leaves the turn open (UNRESOLVED). An answer that the store refuses for its size or form is
    still returned, and the turn is closed without its dialogue."""
    if not isinstance(question, str) or not question.strip():
        raise ValueError('a question is required')
    if _id(turn_id).startswith(_OPEN):
        raise ValueError('invalid turn_id')
    _id(_OPEN + turn_id)
    history = store.load(identity, conversation_id)
    entry = next((m for m in history.messages if m.message_id == turn_id), None)
    if entry is not None:
        return TurnResult('REPEATED', turn_id, history.version, entry=entry, remembered=bool(entry.turn))
    waiting = open_turn(history)
    if waiting == turn_id:
        return TurnResult('UNRESOLVED', turn_id, history.version)
    if waiting is not None:
        raise ConversationConflict('another turn of this conversation is open')
    if expected_version is not None and expected_version != history.version:
        raise ConversationConflict('stale version')
    window = (memory or SlidingWindowMemory()).prune(history_messages(history, visible), max_tokens, config)
    version = store.compare_and_append(identity, conversation_id, history.version,
                                       ConversationMessage(_OPEN + turn_id, '', status='OPEN')).version
    try:
        answer = work(window, turn_key(identity, conversation_id, turn_id))
        if not isinstance(answer, TurnAnswer):
            raise TypeError('the work of a turn returns a TurnAnswer')
    except Exception:
        try:
            _close(store, identity, conversation_id, version, ConversationMessage(turn_id, '', status='FAILED'))
        except Exception as e:                      # the first error is the one to report
            logging.warning('a failed turn stays open: %s', type(e).__name__)
        raise
    closed = ConversationMessage(turn_id, '', answer.evidence, answer.workflow, status='DONE')
    if answer.remember:
        turn = ({'role': 'user', 'content': question}, *answer.messages, {'role': 'assistant', 'content': answer.text})
        try:
            done = _close(store, identity, conversation_id, version, ConversationMessage(
                turn_id, '', answer.evidence, answer.workflow, turn, 'DONE'))
            return TurnResult('DONE', turn_id, done.version, answer, done.messages[-1], True)
        except ValueError as e:
            logging.warning('a turn is closed without its dialogue, which the store refused: %s', e)
    done = _close(store, identity, conversation_id, version, closed)
    return TurnResult('DONE', turn_id, done.version, answer, done.messages[-1])


def abandon_turn(store: ConversationStore, identity: Identity, conversation_id: str, turn_id: str) -> int:
    """Close an open turn whose process stopped, so that the conversation goes on. Returns the new version. First
    check with turn_key() whether its workflow took effect. If the work still runs, its answer can no longer be
    stored: only one of the two closes the turn."""
    history = store.load(identity, conversation_id)
    if open_turn(history) != turn_id:
        raise ConversationConflict('this turn is not open')
    return store.compare_and_append(identity, conversation_id, history.version,
                                    ConversationMessage(turn_id, '', status='ABANDONED')).version
