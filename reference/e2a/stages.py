"""E2A: governance as stages (v1.2, design note 04).

A governance engine is an ordered list of stages. Ingress stages screen the state
before the model or any tool sees it; egress stages screen the response. Every
refusal is a typed GovernanceRefusal (code, stage, reason, retryable) that is also an
instance of the exception type v1.1 raised for the same case, so existing
`except PermissionError` / `except ValueError` / `except NFRViolationError` still work.
"""
import contextlib
import re
import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass, field, fields as dataclass_fields, is_dataclass
from typing import Any, Callable, Dict, Iterable, Iterator, List, Mapping, Optional, Pattern, Sequence, Tuple

from .config import resolve_config, strict_flag
from .core import DehydrationInterrupt, NFRViolationError


class GovernanceRefusal(Exception):
    """A governance stage refused the request."""
    code = 'REFUSED'
    retryable = False

    def __init__(self, reason: str, stage: str = '', code: Optional[str] = None,
                 retryable: Optional[bool] = None) -> None:
        super().__init__(reason)
        self.reason, self.stage = reason, stage
        if code is not None:
            self.code = code
        if retryable is not None:
            self.retryable = retryable


class CapacityRefusal(GovernanceRefusal, NFRViolationError):
    """Too many requests in flight, or a dependency is down. The caller may try again later."""
    code, retryable = 'CAPACITY', True


class TokenBudgetRefusal(GovernanceRefusal, ValueError):
    """The token budget of the request is used up."""
    code = 'TOKEN_BUDGET'


class FirewallRefusal(GovernanceRefusal, PermissionError):
    """The input was refused: injected instructions, too long, or blocked by a classifier."""
    code = 'FIREWALL'


class SandboxRefusal(GovernanceRefusal, PermissionError):
    """An MCP tool was about to run without a declared sandbox."""
    code = 'SANDBOX'


class ToolRefusal(GovernanceRefusal, PermissionError):
    """The agent may not use this tool."""
    code = 'TOOL_DENIED'


class ApprovalRequired(DehydrationInterrupt):
    """Raised by ApprovalStage: the workflow pauses (dehydrates) until a decision."""

    def __init__(self, reason: str, stage: str = 'approval') -> None:
        super().__init__(reason)
        self.reason, self.stage = reason, stage


class IngressStage(ABC):
    """Screens the state before the model or any tool sees it.

    phase: 'screen' stages run before the agent's _prepare (nothing, not even a read
    or a retrieval, sees an unscreened request); 'decide' stages run after _prepare,
    because they need the facts it read (ApprovalStage needs the amount)."""
    name = 'ingress'
    phase = 'screen'

    @abstractmethod
    def check(self, state: Dict[str, Any], ctx, messages) -> Dict[str, Any]:
        """Return the (possibly redacted) state, or raise a GovernanceRefusal."""


class EgressStage(ABC):
    """Screens the response before the caller sees it."""
    name = 'egress'

    @abstractmethod
    def redact(self, response: Any, state: Dict[str, Any], ctx, messages) -> Any:
        """Return the (possibly redacted) response."""


# --------------------------------------------------------------------- built-in stages
class InflightLimiter:
    """Counts requests in flight; use `with limiter.slot():` around a request."""

    def __init__(self, limit: int) -> None:
        self.limit, self.inflight, self._lock = int(limit), 0, threading.Lock()

    @contextlib.contextmanager
    def slot(self):
        """Count one request while the block runs. It does not refuse; CapacityStage does."""
        with self._lock:
            self.inflight += 1
        try:
            yield self
        finally:
            with self._lock:
                self.inflight -= 1

    def available(self) -> bool:
        """Is the number of requests in flight within the limit?"""
        return self.inflight <= self.limit


class CapacityStage(IngressStage):
    """Admission control: refuse (retryable) when over capacity or a dependency's
    circuit is open, before any model or tool is touched."""
    name = 'capacity'

    def __init__(self, limiter: Optional[InflightLimiter] = None, breakers: Iterable[Any] = ()) -> None:
        self.limiter, self.breakers = limiter, list(breakers)

    def check(self, state, ctx, messages):
        """Raise CapacityRefusal when the limiter is over its limit or a circuit is open."""
        if self.limiter is not None and not self.limiter.available():
            raise CapacityRefusal('execution capacity exceeded; retry later', self.name)
        # v1.23.0 (E2A-008): CircuitBreaker.state is 'closed', 'half_open' or 'open'
        if any(str(getattr(b, 'state', '')).lower() == 'open' for b in self.breakers):
            raise CapacityRefusal('a dependency circuit is open; retry later', self.name)
        return state


class TokenBudgetStage(IngressStage):
    """Stops the request before another model call once ctx.setting('max_token_budget')
    is used up (counted in state['cumulative_tokens_used'])."""
    name = 'token_budget'

    def check(self, state, ctx, messages):
        """Raise TokenBudgetRefusal when the tokens used so far reach max_token_budget."""
        budget = float(ctx.setting('max_token_budget', float('inf')))
        used = state.get('cumulative_tokens_used', 0)
        if used >= budget:
            raise TokenBudgetRefusal(f'token budget exhausted: used {used}, limit {budget}', self.name)
        return state


class ApprovalStage(IngressStage):
    """Pauses the workflow for a human decision. `required(state, ctx)` decides whether
    this request needs approval (default: state['requires_human_approval']); a request
    that carries state['approval_granted'] passes. Only resume() sets it: execute() removes
    it from the request. The workflow stores the checkpoint and continues it with resume()."""
    name = 'approval'
    phase = 'decide'

    def __init__(self, required: Optional[Callable[[Dict[str, Any], Any], bool]] = None,
                 reason: str = 'human approval required') -> None:
        self.required = required or (lambda state, ctx: bool(state.get('requires_human_approval')))
        self.reason = reason

    def check(self, state, ctx, messages):
        """Raise ApprovalRequired when the request needs an approval and has none."""
        if self.required(state, ctx) and not state.get('approval_granted'):
            messages.info('approval_required', reason=self.reason)
            raise ApprovalRequired(self.reason, self.name)
        return state


class SandboxStage(IngressStage):
    """Before a pending MCP tool execution: the runtime must declare a sandbox profile."""
    name = 'sandbox'

    def check(self, state, ctx, messages):
        """Raise SandboxRefusal when an MCP tool is pending and no sandbox_profile is set."""
        if state.get('pending_mcp_tool_execution') and not ctx.setting('sandbox_profile', None):
            raise SandboxRefusal('MCP tool execution requires a sandboxed runtime', self.name)
        return state


Redaction = Tuple[str, Pattern, str]      # (name, pattern, mask)


def compile_redactions(rules: Iterable[Dict[str, str]]) -> List[Redaction]:
    """[{'name', 'pattern', 'mask'}] -> compiled rules (the shape of a policy file)."""
    return [(r['name'], re.compile(r['pattern']), r['mask']) for r in rules]


def redact_text(text: str, rules: Sequence[Redaction]) -> Tuple[str, List[str]]:
    """The text with every match replaced by its mask, and the names of the rules that matched."""
    found = []
    for name, pattern, mask in rules:
        text, count = pattern.subn(mask, text)
        if count:
            found.append(name)
    return text, found


def _mask_nested(value: Any, mask: Callable[[str], Tuple[str, int]]) -> Tuple[Any, int]:
    """mask(text) -> (text, count) on every text in a parsed value, at any depth. Field names, numbers and the
    structure stay. Returns a masked copy and the sum of the counts."""
    if isinstance(value, str):
        return mask(value)
    if isinstance(value, dict):
        done = {k: _mask_nested(v, mask) for k, v in value.items()}
        return {k: v for k, (v, _) in done.items()}, sum(n for _, n in done.values())
    if type(value) in (list, tuple):
        items = [_mask_nested(v, mask) for v in value]
        return type(value)(v for v, _ in items), sum(n for _, n in items)
    return value, 0


# What a model answered: the text, and the same content parsed, with the errors that quote it
_ANSWER_FIELDS = ('text', 'structured_output', 'schema_errors')


# Single words by nature: who asks, which request it is, how it stands. One with spaces is checked as text
_IDENTIFIERS = frozenset({'tenant_id', 'user_id', 'requested_by', 'approved_by', 'correlation_id', 'idempotency_key',
                          'checkpoint_id', 'trace_context', 'status', 'idempotency_status', 'evaluation', 'outcome'})
# The framework's records of the run: no prompt and no tool is built from them
_RUN_RECORDS = frozenset({'trajectory', 'steps', 'message_log', 'failed_keys', 'failure', 'refusal', 'model_refusal',
                          'eval_outcome', 'redactions'})


def _children(value: Any) -> Optional[Mapping]:
    """The named fields of a mapping, a dataclass or a pydantic model; None for anything else."""
    if isinstance(value, Mapping):
        return value
    if isinstance(value, type):
        return None
    names = [f.name for f in dataclass_fields(value)] if is_dataclass(value) else getattr(type(value), 'model_fields', None)
    return {name: getattr(value, name, None) for name in names} if isinstance(names, (list, dict)) else None


def _trusted_paths(names: Iterable[str], setting: str) -> frozenset:
    if isinstance(names, str):
        raise TypeError(f"{setting} is a list of field names, for example ['policy_text']")
    return frozenset(tuple(name.split('.')) for name in names)


def _state_texts(state, ctx, messages, trusted) -> Iterator[Tuple[Tuple[str, ...], str]]:
    """(path, text) for every text that a request brings in: nested ones too, and field names with spaces.
    Without the trusted paths, the framework's records of the run, identifiers without spaces, and what an
    earlier agent of the same run answered."""
    skipped = _RUN_RECORDS
    if any(entry.get('event') == 'agent_run_complete' for entry in messages or ()) or (
            getattr(ctx, 'trace', None) or {}).get('resumed_from'):
        skipped = _RUN_RECORDS | {'response', 'errors'}      # an agent of this run wrote them
    todo, seen = [((), state)], set()
    while todo:
        path, value = todo.pop()
        if path in trusted or (len(path) == 1 and path[0] in skipped):
            continue
        if isinstance(value, str):
            if path[0] not in _IDENTIFIERS or re.search(r'\s', value):
                yield path, value
            continue
        if id(value) in seen:                        # a state may hold a loop
            continue
        children = _children(value)
        if children is not None:
            seen.add(id(value))
            for name in children:
                if isinstance(name, str) and re.search(r'\s', name):
                    yield path + ('(field name)',), name
            todo.extend((path + (str(name),), item) for name, item in reversed(list(children.items())))
        elif isinstance(value, (list, tuple, set, frozenset)):
            seen.add(id(value))
            todo.extend((path, item) for item in reversed(list(value)))


class FirewallStage(IngressStage):
    """Semantic firewall: refuses prompt-injection patterns, and masks sensitive data and refuses over-long
    input before any prompt is built.

    v1.24.0 (E2A-014): the injection patterns are searched in EVERY text of the state, nested ones too
    (an email body, a line of an order), because any of them can reach a prompt or a tool. Masking and
    `max_chars` change or limit business data, so they still apply only to `fields`.

    trusted_fields  fields whose text may contain such a sentence, for example a policy document of your
                    own: ('policy_text', 'mail.signature'). A dot goes one level down (through lists too);
                    everything below a trusted field is trusted.

    Not searched: the framework's records of the run (trajectory, steps, eval_outcome, ...), identifiers
    and field names without spaces, and the `response` and `errors` of an earlier agent of the same run."""
    name = 'firewall'

    def __init__(self, injection_patterns: Iterable[str] = (), redactions: Sequence[Redaction] = (),
                 fields: Sequence[str] = ('query',), max_chars: Optional[int] = None,
                 trusted_fields: Iterable[str] = ()) -> None:
        self._trusted = _trusted_paths(trusted_fields, 'trusted_fields')
        self.patterns = [re.compile(p, re.I) for p in injection_patterns]
        self.redactions, self.fields, self.max_chars = list(redactions), tuple(fields), max_chars
        self.trusted_fields = tuple(trusted_fields)

    def _injected(self, state, ctx, messages) -> Optional[str]:
        """The path of the first text that matches an injection pattern."""
        if not self.patterns:
            return None
        for path, text in _state_texts(state, ctx, messages, self._trusted):
            if any(p.search(text) for p in self.patterns):
                return '.'.join(path)
        return None

    def check(self, state, ctx, messages):
        """Raise FirewallRefusal for an injected instruction in any text, or for a field that is too long. Then
        mask sensitive data in `fields`."""
        for field in self.fields:
            value = state.get(field)
            if isinstance(value, str) and self.max_chars and len(value) > self.max_chars:
                raise FirewallRefusal(f'{field} longer than {self.max_chars} characters', self.name)
        found_in = self._injected(state, ctx, messages)
        if found_in is not None:
            raise FirewallRefusal('request refused by the semantic firewall (prompt injection) in field '
                                  f'{found_in[:80]!r}', self.name)
        for field in self.fields:
            value = state.get(field)
            if not isinstance(value, str):
                continue
            state[field], found = redact_text(value, self.redactions)
            if found:
                state['redactions'] = sorted(set(state.get('redactions', [])) | set(found))
                messages.info('redacted', field=field, kinds=found)
        return state


class RedactionStage(EgressStage):
    """Masks sensitive data in the response before the caller sees it: in `text` and, since v1.28.0 (E2A-098), in
    every text of `structured_output` and `schema_errors`, nested ones too. `fields` names other fields."""
    name = 'redaction'

    def __init__(self, redactions: Sequence[Redaction] = (), fields: Sequence[str] = _ANSWER_FIELDS) -> None:
        self.redactions, self.fields = list(redactions), tuple(fields)

    def redact(self, response, state, ctx, messages):
        """Mask the response: its named fields when it is a dict, or the whole text."""
        def mask(text):
            masked, kinds = redact_text(text, self.redactions)
            return masked, len(kinds)
        if isinstance(response, dict):
            for field in self.fields:
                if field in response:
                    response[field], _ = _mask_nested(response[field], mask)
        elif isinstance(response, str):
            response, _ = mask(response)
        return response


# --------------------------------------------------------------------- v1.6.1 classifier stages
@dataclass
class GuardrailVerdict:
    """What a classifier (a managed guardrail service, a local safety model) says about a text."""
    allowed: bool
    categories: List[str] = field(default_factory=list)
    sanitized: Optional[str] = None          # masked text, when the classifier returns one
    detail: str = ''


class ManagedGuardrailStage(IngressStage):
    """v1.6.1 (design note MP-04, P21): screening by a classifier, as one more ingress stage
    next to the pattern FirewallStage (cheap first screen, then the model-based one).

    A subclass implements only _screen(text, ctx) -> GuardrailVerdict; which service it asks
    is the provider layer's business. E2A owns the rules, the same for every classifier:
    * EVERY text of the state is screened, nested ones too (v1.28.0, E2A-088), as FirewallStage does,
      because any of them can reach a prompt or a tool. Each different text is one call of the
      classifier; texts without a letter (amounts, dates) are not sent;
    * `guardrail_trusted_fields` are not screened, for example a policy document of your own:
      ['policy_text', 'mail.signature']. A dot goes one level down (through lists too);
    * a block is FirewallRefusal (callers and tests see one type, whoever screened);
    * a classifier error fails CLOSED (FirewallRefusal) unless `guardrail_fail_open`;
    * a sanitized text replaces the field, and is logged as guardrail_masked, but only in
      `guardrail_fields` (default: query). Elsewhere it is business data, which stays as it is; the log
      then has guardrail_not_masked with the place, never the text."""
    name = 'managed_guardrail'
    phase = 'screen'
    capabilities = frozenset({'guardrails'})

    def __init__(self, config: Optional[Dict[str, Any]] = None, client: Any = None,
                 fail_open: Optional[bool] = None) -> None:
        self.config = dict(config or {})
        self.fields = list(resolve_config('guardrail_fields', self.config))
        trusted = resolve_config('guardrail_trusted_fields', self.config) or ()
        self._trusted, self.trusted_fields = _trusted_paths(trusted, 'guardrail_trusted_fields'), tuple(trusted)
        self.fail_open = strict_flag('guardrail_fail_open',
                                     resolve_config('guardrail_fail_open', self.config) if fail_open is None else fail_open)
        self._client = client

    @property
    def client(self) -> Any:
        """The client of the classifier, built on first use."""
        if self._client is None:
            self._client = self._build_client(self.config)
        return self._client

    def _build_client(self, config: Dict[str, Any]) -> Any:
        """Hook: the classifier's client, built on first use. Default: none."""
        return None

    @abstractmethod
    def _screen(self, text: str, ctx) -> GuardrailVerdict:
        """Ask the classifier about one text."""

    def _verdict(self, text, ctx, messages) -> Optional[GuardrailVerdict]:
        try:
            return self._screen(text, ctx)
        except Exception as e:                       # classifier down or throttled
            messages.warn('guardrail_unavailable', stage=self.name, error=type(e).__name__)
            if self.fail_open:
                return None
            raise FirewallRefusal(f'{self.name} unavailable; not screened', self.name) from e

    def _refuse(self, verdict, messages):
        messages.warn('guardrail_blocked', stage=self.name, categories=verdict.categories)
        cats = f" ({', '.join(verdict.categories)})" if verdict.categories else ''
        raise FirewallRefusal(f'refused by {self.name}{cats}', self.name)

    def screen_text(self, text: str, ctx, messages) -> str:
        """Public (v1.6.1): screen one text under this stage's rules; returns the text to use
        (sanitized when the classifier masked it) or raises FirewallRefusal. The egress
        variant and a project's own checks call it."""
        verdict = self._verdict(text, ctx, messages)
        if verdict is None:
            return text
        if not verdict.allowed:
            self._refuse(verdict, messages)
        return verdict.sanitized if verdict.sanitized is not None else text

    def check(self, state, ctx, messages):
        """Screen every text of the state. A blocked text raises FirewallRefusal; a masked one replaces the field
        when the field is one of guardrail_fields."""
        seen = {}                                    # text -> what the classifier wants in its place
        for name in self.fields:
            value = state.get(name)
            if not isinstance(value, str) or not value:
                continue
            screened = self.screen_text(value, ctx, messages)
            seen.update({value: screened, screened: screened})
            if screened != value:
                state[name] = screened
                messages.info('guardrail_masked', stage=self.name, field=name)
        for path, text in _state_texts(state, ctx, messages, self._trusted):
            if text not in seen:
                if not any(c.isalpha() for c in text):
                    continue
                seen[text] = self.screen_text(text, ctx, messages)
            if seen[text] != text:
                # a name that the caller chose may hold the sensitive text itself
                field = '.'.join(p if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_-]{0,63}', p) else '(field name)' for p in path)
                messages.warn('guardrail_not_masked', stage=self.name, field=field)
        return state


class ManagedGuardrailEgressStage(EgressStage):
    """v1.6.1: the same classifier on the way out: the response text and, since v1.28.0
    (E2A-098), every text of `structured_output` and `schema_errors`. Each different text is one
    call of the classifier. `fields` names other fields. A blocked response is FirewallRefusal; a
    sanitized text replaces the original. Shares the subclass's _screen by composition: pass the
    ingress stage; its public screen_text() is used."""
    name = 'managed_guardrail_egress'
    capabilities = frozenset({'guardrails'})

    def __init__(self, screen: ManagedGuardrailStage, fields: Sequence[str] = _ANSWER_FIELDS) -> None:
        self.screen, self.fields = screen, tuple(fields)

    def redact(self, response, state, ctx, messages):
        """Screen the text of the response. A blocked one raises FirewallRefusal; a masked one replaces it."""
        seen = {}

        def one(text):
            if text and text not in seen:
                seen[text] = self.screen.screen_text(text, ctx, messages)
            return seen.get(text, text), 0
        if isinstance(response, str):
            return one(response)[0]
        if isinstance(response, dict):
            for field in self.fields:
                if field in response:
                    response[field], _ = _mask_nested(response[field], one)
        return response
