"""E2A: the declared-parameter propagation contract (v1.2).

Every lifecycle hook receives role-separated, declared parameters, and declares only the ones it
uses:

    ctx          RequestContext  input, frozen: tenant, correlation, idempotency key,
                                 deadline, settings (the resolved configuration), trace
    state        dict            the business data
    io_read      ReadAccess      reads: replay-safe tools and named resources
    io_modify    ModifyAccess    material effects: tools called with an idempotency key
                                 and typed outcomes (given only to the step that acts)
    messages     MessageLog      output: messages and evidence
    failed_keys  FailedKeys      output: items that failed, without stopping the batch

The entry point creates these once per request and passes the same objects down.
The context is never written into the state.
"""
import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
import hashlib
import json
import re
import time
import uuid
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Any, Dict, Iterable, List, Mapping, Optional

from .config import E2A_CONFIG, resolve_config
from .core import Deadline, PhysicalOutcome, masked_payload_refusal
from .observability import open_span
from .resilience import run_sync, _await_bridge, _on_bridge
from .stages import ToolRefusal

_UNSET = object()

# Keys that are object references or per-call values, not settings.
_NOT_SETTINGS = {'llm_service', 'governance_engine', 'observability_engine', 'idempotency_store', 'checkpoint_store',
                 'tools', 'resources'}


class _UserToken:
    """The token of one `with gateway_user(...)` block. No repr shows it, and leaving the block empties it, so a
    task that was started in the block and still runs has no token either."""
    __slots__ = ('tenant_id', 'token')

    def __init__(self, tenant_id, token):
        self.tenant_id, self.token = tenant_id, token


_user_token = ContextVar('e2a_user_token', default=None)


@contextmanager
def gateway_user(token: str, *, tenant_id: str):
    """Run a workflow or an agent with the token of the user who asks (v1.28.0, E2A-090):

        with gateway_user(user_token, tenant_id='acme'):
            workflow.execute(state, config)

    Inside the block io_read and io_modify pass it as `gateway_token` to the tools that declare
    `sends_user_token = True` (the gateway tools of the managed providers do), and only for requests of this tenant.
    It is in no state, config, log, span, checkpoint, claim or trajectory. So a workflow that paused has no token
    any more: resume() needs its own block, and then the token of the person on whose behalf it continues.
    tenant_id and token come from the verified identity, never from the request body.

    Not around a `yield`: between two pieces of a generator the code that reads it runs inside the block too, and
    a generator that is closed elsewhere ends the block there. Open the block around the code that reads."""
    if type(tenant_id) is not str or not tenant_id.strip():
        raise ValueError('gateway_user(): a tenant_id is required')
    # a client library quotes an illegal header value in its error text: such a token does not get that far
    if type(token) is not str or not re.fullmatch(r'[\x21-\x7e]+', token):
        raise ValueError('gateway_user(): the token must be a text without spaces or control characters')
    holder = _UserToken(tenant_id, token)
    reset = _user_token.set(holder)
    try:
        yield
    finally:
        holder.token = None                  # wherever a copy of the context still is, it has no token now
        try:
            _user_token.reset(reset)
        except ValueError:                   # left in another context, for example a generator that was closed there
            pass


def _without(token: str, value: Any) -> Any:
    """The value of a tool's answer with the token masked, should the tool repeat it."""
    if isinstance(value, str):
        return value.replace(token, '[USER_TOKEN]') if token in value else value
    if isinstance(value, dict):
        return {_without(token, k): _without(token, v) for k, v in value.items()}
    if type(value) in (list, tuple, set, frozenset):
        return type(value)(_without(token, v) for v in value)
    if isinstance(value, (bytes, bytearray)):
        return value.replace(token.encode(), b'[USER_TOKEN]')
    if token in _repr(value):                # any other object that shows it
        return _without(token, _repr(value))
    return value


def _repr(value: Any) -> str:
    try:
        return repr(value)
    except Exception:
        return ''


def _without_token(token: Optional[str], error: Exception) -> Exception:
    """The error itself; or, if the token stands in it or in an error behind it (__cause__, __context__, a group),
    a new one of the same kind with a clean text and nothing behind it. A log prints the whole chain."""
    todo, seen, found = [error] if token else [], set(), False
    while todo:
        one = todo.pop()
        if one is None or id(one) in seen:
            continue
        seen.add(id(one))
        found = found or any(token in text for text in (str(one), _repr(one.args), _repr(getattr(one, '__notes__', ()))))
        todo += [one.__cause__, one.__context__, *getattr(one, 'exceptions', ())]
    if not found:
        return error
    clean = (PermissionError if isinstance(error, PermissionError) else ValueError)(_without(token, str(error)))
    if isinstance(getattr(error, 'retryable', None), bool):
        clean.retryable = error.retryable
    return clean


@dataclass(frozen=True)
class RequestContext:
    """The request's identity and settings: Frozen."""
    tenant_id: Optional[str]
    correlation_id: str
    idempotency_key: Optional[str] = None
    deadline: Optional[Deadline] = None
    settings: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    trace: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))

    @classmethod
    def begin(cls, *, tenant_id: str, config: Optional[Mapping[str, Any]] = None,
              correlation_id: Optional[str] = None, idempotency_key: Optional[str] = None,
              deadline: Any = None, trace: Optional[Mapping[str, str]] = None,
              overrides: Optional[Mapping[str, Any]] = None, require_tenant: bool = True) -> 'RequestContext':
        """Create the context once, at the outermost entry point. Settings are resolved a
        single time through the central registry (kwargs > config > env > default), for
        every registered key, plus any application keys present in `config`."""
        if not tenant_id and require_tenant:
            raise ValueError('a tenant_id is required to start a request')
        config = dict(config or {})
        overrides = {k: v for k, v in dict(overrides or {}).items() if k in E2A_CONFIG}
        settings: Dict[str, Any] = {k: v for k, v in config.items() if k not in _NOT_SETTINGS}
        for key in E2A_CONFIG:
            if key not in _NOT_SETTINGS:
                settings[key] = resolve_config(key, config, overrides)
        if deadline is None:
            seconds = float(settings.get('request_deadline_seconds') or 0)
            deadline = Deadline.after(seconds) if seconds > 0 else None
        return cls(tenant_id=tenant_id, correlation_id=correlation_id or str(uuid.uuid4()),
                   idempotency_key=idempotency_key, deadline=Deadline.coerce(deadline),
                   settings=MappingProxyType(settings), trace=MappingProxyType(dict(trace or {})))

    def child(self, **changes) -> 'RequestContext':
        """The same request with a narrower scope, for example a tool call with its own key."""
        return replace(self, **changes)

    def setting(self, key: str, default: Any = _UNSET) -> Any:
        """A setting of this request, as resolved at its start. Without a default, an unknown key raises KeyError."""
        if key in self.settings:
            return self.settings[key]
        if default is not _UNSET:
            return default
        raise KeyError(f"'{key}' is not a setting of this request")

    def expired(self) -> bool:
        """Has the deadline of the request passed? False without a deadline."""
        return bool(self.deadline and self.deadline.expired())


class MessageLog:
    """Output: messages and evidence. Appends to the request's
    log list, the same list v1.1 code knows as message_log."""

    def __init__(self, entries: Optional[List[dict]] = None, correlation_id: Optional[str] = None,
                 source: str = '') -> None:
        self.entries: List[dict] = entries if entries is not None else []
        self.correlation_id, self.source = correlation_id, source

    def add(self, level: str, event: str, **fields) -> None:
        """Append one entry with time, correlation id, level, event and the given fields."""
        import time
        self.entries.append({'timestamp': time.time(), 'correlation_id': self.correlation_id,
                             'level': level, 'event': event, 'class': self.source, **fields})

    def info(self, event: str, **fields) -> None:
        """Append an entry with level INFO."""
        self.add('INFO', event, **fields)

    def warn(self, event: str, **fields) -> None:
        """Append an entry with level WARN."""
        self.add('WARN', event, **fields)

    def error(self, event: str, **fields) -> None:
        """Append an entry with level ERROR. record_telemetry() counts it as an error."""
        self.add('ERROR', event, **fields)

    def __iter__(self):
        return iter(self.entries)

    def __len__(self) -> int:
        return len(self.entries)


class FailedKeys:
    """Output: keys of items that failed. Appends to the
    request's list, the same list v1.1 code knows as failed_keys."""

    def __init__(self, keys: Optional[List[str]] = None) -> None:
        self.keys: List[str] = keys if keys is not None else []

    def add(self, key: str) -> None:
        """Add the key, unless it is already in the list."""
        if key not in self.keys:
            self.keys.append(key)

    def __contains__(self, key) -> bool:
        return key in self.keys

    def __iter__(self):
        return iter(self.keys)

    def __len__(self) -> int:
        return len(self.keys)


class ToolDenied(ToolRefusal):
    """The calling class is not allowed to use this tool (a governance refusal,
    code TOOL_DENIED; also a PermissionError, as in v1.1)."""


class _Access:
    material = False

    def __init__(self, ctx: RequestContext, config: Optional[Mapping[str, Any]] = None,
                 tools: Optional[Mapping[str, Any]] = None, resources: Optional[Mapping[str, Any]] = None,
                 allowed: Optional[Iterable[str]] = None, messages: Optional[MessageLog] = None,
                 trajectory: Optional[List[Dict[str, Any]]] = None) -> None:
        config = config or {}
        self._ctx, self._config, self._messages = ctx, dict(config), messages
        self._authorize = None
        self._trajectory = trajectory          # v1.9.0: every call recorded (state['trajectory'])
        self.outcomes: List[PhysicalOutcome] = []    # v1.20.1: the typed outcome of every finished call
        self._tools = dict(tools if tools is not None else config.get('tools') or {})
        self._resources = dict(resources if resources is not None else config.get('resources') or {})
        self._allowed = set(allowed) if allowed is not None else None

    def resource(self, name: str) -> Any:
        """A named object the application registered under config['resources'] (a store, a
        RAG pipeline, a client)."""
        if name not in self._resources:
            raise KeyError(f"no resource named '{name}'")
        return self._resources[name]

    def allows(self, name: str) -> bool:
        """May this agent use this tool (its allowed_tools, or the engine's tool_policy)?"""
        return self._allowed is None or name in self._allowed

    def _record(self, name: str, payload: Mapping[str, Any], outcome: str, status: str, started: float) -> None:
        if self._trajectory is None:
            return
        details = {"kind": "tool", "tool": name, "access": "modify" if self.material else "read",
                   "outcome": outcome, "status": status, "latency_ms": round((time.time() - started) * 1000, 1)}
        if getattr(self._tools.get(name), "record_payload", True) is False:
            self._trajectory.append(details)
            return
        args = {k: (v if len(str(v)) <= 200 else str(v)[:200]) for k, v in dict(payload).items()
                if isinstance(v, (str, int, float, bool)) or v is None}
        details.update(args=args, payload_sha256=hashlib.sha256(json.dumps(
            dict(payload), sort_keys=True, default=str).encode()).hexdigest()[:16])
        self._trajectory.append(details)

    @contextmanager
    def _attempt(self, name, payload):
        started = time.time()
        result = {}
        with open_span(self._config.get('observability_engine'), 'tool', f'execute_tool {name}', {
                'gen_ai.operation.name': 'execute_tool', 'gen_ai.tool.name': name,
                'e2a.tool.access': 'modify' if self.material else 'read', 'e2a.tenant_id': self._ctx.tenant_id,
                'e2a.correlation_id': self._ctx.correlation_id}) as span:
            try:
                yield result, span
            except ToolDenied:
                self._record(name, payload, 'DENIED', 'DENIED', started)
                raise
            except asyncio.CancelledError:
                self._record(name, payload, 'UNKNOWN' if self.material else 'NOT_COMMITTED', 'CANCELLED', started)
                raise
            except Exception as error:
                self._record(name, payload, 'ERROR', type(error).__name__, started)
                raise
            outcome, status = PhysicalOutcome(result['outcome']), str(result.get('status', ''))
            self.outcomes.append(outcome)
            self._record(name, payload, outcome.value, status, started)
            span.set_attributes({'e2a.outcome': outcome.value, 'e2a.status': status or None})
            if result.get('physical_success') is False or outcome is PhysicalOutcome.UNKNOWN:
                span.record_error(status or outcome.value, str(result['error']) if result.get('error') else None)

    def _prepare_call(self, name, payload):
        if name not in self._tools:
            raise KeyError(f"no tool named '{name}'")
        if self._allowed is not None and name not in self._allowed:
            raise ToolDenied(f"tool '{name}' is not allowed here (check the agent's allowed_tools, and its exact "
                             f"agent_name in the governance engine's tool_policy)")
        tool = self._tools[name]
        if self.material != bool(getattr(tool, 'material', False)):
            kind = 'material' if getattr(tool, 'material', False) else 'read-only'
            where = 'io_modify' if self.material else 'io_read'
            raise ToolDenied(f"tool '{name}' is {kind}; it cannot be called through {where}")
        if self._authorize is not None and (not self._ctx.tenant_id or self._ctx.expired()):
            raise ToolDenied('active tenant context required for scoped reads')
        if self._authorize is not None and self._authorize(self._ctx, name, deepcopy(payload)) is not True:
            raise ToolDenied(f"access denied for '{name}'")
        timeout = float(self._ctx.setting('timeout', 5.0)) * (1 + int(self._ctx.setting('retries', 0))) + 1.0
        if self._ctx.deadline:
            timeout = max(0.01, min(timeout, self._ctx.deadline.remaining()))
        return tool, timeout

    def _user(self, tool) -> Dict[str, str]:
        """The token of gateway_user() as a keyword, for a tool that sends it and a request of its tenant."""
        user = _user_token.get()
        if user is None or not user.token or user.tenant_id != self._ctx.tenant_id \
                or getattr(tool, 'sends_user_token', False) is not True:
            return {}
        return {'gateway_token': user.token}

    def _settle(self, name, result, span, user, answer, error):
        """What the tool answered or raised, without the user's token. Called outside every `except`, so that an
        error raised here has no other one behind it."""
        token = user.get('gateway_token')
        if isinstance(error, (PermissionError, ValueError, KeyError)):
            raise _without_token(token, error)
        if error is not None:
            outcome = PhysicalOutcome.UNKNOWN if self.material else PhysicalOutcome.NOT_COMMITTED
            answer = dict(status='ERROR', physical_success=False, outcome=outcome, error=str(error))
        result.update(_without(token, dict(answer)) if token else answer)
        if error is not None:
            span.record_error(type(error).__name__, result['error'])
        if self.material:
            result['outcome'] = PhysicalOutcome(result.get('outcome') or (
                PhysicalOutcome.COMMITTED if result.get('physical_success') else PhysicalOutcome.NOT_COMMITTED))
        else:   # a read commits nothing; physical_success still says whether the read worked
            result['outcome'] = PhysicalOutcome.NOT_COMMITTED
        if self._messages is not None:
            self._messages.info('tool_call', tool=name, outcome=result['outcome'].value)

    def _masked(self, name, payload) -> Optional[Dict[str, Any]]:
        """v1.28.0 (E2A-091): a material call with a masked value is not sent."""
        refusal = masked_payload_refusal(payload) if self.material else None
        if refusal and self._messages is not None:
            self._messages.warn('tool_call_masked_payload', tool=name)
        return refusal

    def _call(self, name, payload, **kwargs):
        if self._authorize is not None:
            payload = deepcopy(dict(payload))
        with self._attempt(name, payload) as (result, span):
            tool, timeout = self._prepare_call(name, payload)
            if _on_bridge():
                raise RuntimeError('use await access.acall on the bridge loop')
            answer, failure, user = self._masked(name, payload), None, self._user(tool)
            if answer is None:
                try:
                    answer = dict(run_sync(tool.execute(dict(payload), self._config, ctx=self._ctx, **kwargs, **user),
                                           timeout=timeout))
                except Exception as error:
                    failure = error
            self._settle(name, result, span, user, answer, failure)
            return result

    async def _acall(self, name, payload, **kwargs):
        if self._authorize is not None:
            payload = deepcopy(dict(payload))
        with self._attempt(name, payload) as (result, span):
            tool, timeout = self._prepare_call(name, payload)
            answer, failure, user = self._masked(name, payload), None, self._user(tool)
            if answer is None:
                try:
                    answer = dict(await _await_bridge(
                        tool.execute(dict(payload), self._config, ctx=self._ctx, **kwargs, **user), timeout))
                except Exception as error:
                    failure = error
            self._settle(name, result, span, user, answer, failure)
            return result


class ReadAccess(_Access):
    """`io_read`: replay-safe tool calls (retried freely) and named resources."""
    material = False

    def scoped(self, *, allowed, authorize):
        """Narrow access for adaptive reads. No resource handles or implicit grants."""
        if not isinstance(allowed, (set, frozenset)) or not callable(authorize):
            raise ValueError('explicit read set and per-read authorization required')
        names = allowed if self._allowed is None else self._allowed.intersection(allowed)
        if any(n not in self._tools or getattr(self._tools[n], 'material', False) for n in names):
            raise ToolDenied('only registered reads can be scoped')
        child = ReadAccess(self._ctx, self._config, tools=self._tools, resources={}, allowed=names,
                           messages=self._messages, trajectory=self._trajectory)
        previous = self._authorize
        child._authorize = lambda ctx, name, args: (
            (previous is None or previous(ctx, name, deepcopy(args)) is True)
            and authorize(ctx, name, args) is True)
        return child

    def call(self, name: str, payload: Mapping[str, Any]) -> Dict[str, Any]:
        """Call a read-only tool and wait for its result. It may be retried. From code that runs on an event loop,
        use acall()."""
        return self._call(name, payload, safe_to_retry=True)

    async def acall(self, name: str, payload: Mapping[str, Any]) -> Dict[str, Any]:
        """The same as call(), for async code."""
        return await self._acall(name, payload, safe_to_retry=True)


class ModifyAccess(_Access):
    """`io_modify`: tools with a material effect. Every call carries an idempotency key
    (the request's, unless a narrower one is given) and returns a typed outcome:
    COMMITTED, NOT_COMMITTED or UNKNOWN (a transport failure after the request may
    have been committed: reconcile, never re-send blindly under a new key)."""
    material = True

    def recorded_outcome(self) -> Optional[PhysicalOutcome]:
        """What the finished calls say together when the step itself failed (v1.20.1, E2A-026).
        None without a call. Calls that disagree are UNKNOWN: neither "done" nor "safe to send
        again" is true, so the request waits for reconciliation."""
        kinds = set(self.outcomes)
        return kinds.pop() if len(kinds) == 1 else PhysicalOutcome.UNKNOWN if kinds else None

    def call(self, name: str, payload: Mapping[str, Any], idempotency_key: Optional[str] = None) -> Dict[str, Any]:
        """Call a tool with a material effect and return its typed outcome. The key is the request's, unless a
        narrower one is given. After the deadline nothing is sent, and the outcome is NOT_COMMITTED."""
        key, refusal = self._material_key(name, idempotency_key)
        return refusal or self._call(name, payload, idempotency_key=key)

    async def acall(self, name: str, payload: Mapping[str, Any], idempotency_key: Optional[str] = None) -> Dict[str, Any]:
        """The same as call(), for async code."""
        key, refusal = self._material_key(name, idempotency_key)
        return refusal or await self._acall(name, payload, idempotency_key=key)

    def _material_key(self, name, idempotency_key):
        key = idempotency_key or self._ctx.idempotency_key
        if not key:
            raise ValueError(f"material tool '{name}' needs an idempotency key")
        if self._ctx.expired():
            self.outcomes.append(PhysicalOutcome.NOT_COMMITTED)
            return None, {'status': 'DEADLINE', 'physical_success': False,
                          'outcome': PhysicalOutcome.NOT_COMMITTED,
                          'error': 'request deadline passed before the call'}
        return key, None
