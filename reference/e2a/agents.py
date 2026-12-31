"""E2A: BaseAgent and LLMOnlyAgent.

Split from e2a_base.py in v1.2.0 without code changes; e2a_base re-exports every name."""
import os
import re
import json
import uuid
import time
import asyncio
import inspect
import hashlib
import logging
import threading
import contextlib
import random
import concurrent.futures
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, AsyncGenerator, Callable, Dict, List, Optional

from .core import DehydrationInterrupt, PhysicalOutcome, is_retryable
from .evals import as_outcome
from .context import FailedKeys, MessageLog, ModifyAccess, ReadAccess, RequestContext
from ._contract import accepts_old_names, call_hook, declares_ctx, refuse_v11_hooks
from .stages import GovernanceRefusal
from .config import resolve_config, scoped_config
from ._propagation import _PropagationMixin
from .governance import BaseGovernanceFramework
from .observability import open_span
# ==================================================
# BaseAgent
# ==================================================
 
@dataclass(frozen=True)
class PreparedResponse:
    """Text from governed preparation whose inference usage is already charged.

    A trusted read-only agent can return this from _build_messages to request
    normal evaluation and redaction without another inference call.
    """

    text: str
    refused: bool = False

    def __post_init__(self):
        if type(self.text) is not str or type(self.refused) is not bool:
            raise TypeError("Prepared response requires text and a boolean refusal flag")


class BaseAgent(ABC, _PropagationMixin):
    """One unit of work with a fixed order of steps: governance, reading, policy, an optional model call with
    evaluation and fallback, effects, and confirmation. A subclass implements _build_messages() and the hooks
    its work needs; callers use run()."""

    # v1.26.0: set to False only when _act takes nothing from the model's answer, such as an agent whose
    # model words the confirmation of a posting. See the approval check in run()
    act_uses_model_output: bool = True

    def __init_subclass__(cls, **kwargs):
        """v1.3: a hook with the v1.1 keyword signature is refused when the class is defined."""
        super().__init_subclass__(**kwargs)
        refuse_v11_hooks(cls, ('_prepare', '_apply_policy', '_build_messages', '_evaluate_output',
                               '_fallback', '_act', '_confirm', '_handle_error'))
 
    def run(self, state: Dict[str, Any], config: Dict[str, Any] = None,
            correlation_id: str = None, io_config: Dict[str, Any] = None,
            idempotency_key: str = None, tenant_id: str = None,
            message_log: List[dict] = None, failed_keys: List[str] = None,
            ctx: 'RequestContext' = None, **kwargs) -> Dict[str, Any]:
        """Public entry point. Receives the request context from BaseWorkflow, or
        creates it when run() is called on its own (e.g. in a unit test). Assumes `state`
        already passed BaseValidationService.validate().

        v1.2 (declared-parameter contract): a hook that declares `ctx` receives exactly the
        parameters it declares, from those its step offers:
          _prepare(state, ctx, io_read, agent_log)                  read facts; no side effects
          _apply_policy(state, ctx, io_read, agent_log, failed_keys) the agent's own authorization
          _build_messages(state, ctx)          None, model messages or PreparedResponse
          _evaluate_output(response, state, ctx, agent_log)          confidence
          _fallback(state, ctx, agent_log)                           response below min_confidence
          _act(state, ctx, io_modify, agent_log, failed_keys)        material effects -> outcomes
          _confirm(state, ctx, io_read, outcomes, agent_log)         physical truth -> outcome
          _handle_error(error, state, ctx, agent_log, failed_keys)
        agent_log is the run's output log. Until v1.29.0 it was `messages`, which still works for one release.
        Order for a v1.2 agent: screening stages (capacity, budget, sandbox, firewall) ->
        prepare -> deciding stages (approval) -> _apply_policy (all of them, never either/or)
        -> build -> infer -> evaluate/fallback -> act (only after an accepted evaluation,
        and not after the deadline) -> confirm -> redaction. A v1.1 agent (hooks without
        `ctx`) runs exactly as in v1.1.

        v1.26.0: an approval is given before the model is called. So an approved agent with _act()
        and a model step is refused (MODEL_AFTER_APPROVAL): its model would choose what is posted
        after the decision. Let one step propose and a later step without a model post, or set
        act_uses_model_output = False when _act() uses nothing of the answer."""
        config = scoped_config(config, getattr(self, 'agent_name', type(self).__name__),
                               (ctx.tenant_id if ctx is not None else None) or tenant_id or state.get('tenant_id'))
        given = {'tenant_id': tenant_id, 'correlation_id': correlation_id, 'idempotency_key': idempotency_key}
        if ctx is None:
            ctx = RequestContext.begin(
                tenant_id=tenant_id or state.get('tenant_id'), config=config, require_tenant=False,
                correlation_id=correlation_id or state.get('correlation_id'),
                idempotency_key=idempotency_key or state.get('idempotency_key'),
                deadline=kwargs.get('deadline'), overrides=kwargs)
        else:
            clash = [k for k, v in given.items() if v is not None and v != getattr(ctx, k)]
            if clash:
                raise ValueError(f'run(): {", ".join(clash)} given both in ctx and as a keyword, with different values')
        name = getattr(self, 'agent_name', type(self).__name__)
        with open_span(config.get('observability_engine'), 'run', f'invoke_agent {name}', {      # v1.25.0
                'gen_ai.operation.name': 'invoke_agent', 'gen_ai.agent.name': name, 'e2a.tenant_id': ctx.tenant_id,
                'e2a.correlation_id': ctx.correlation_id}) as span:
            return self.__run(state, config, ctx, io_config, message_log, failed_keys, span, kwargs)

    def __run(self, state, config, ctx, io_config, message_log, failed_keys, span, kwargs) -> Dict[str, Any]:
        """The steps of run(), inside its span."""
        if ctx.deadline is not None:
            kwargs.setdefault('deadline', ctx.deadline)
        messages = MessageLog(message_log, ctx.correlation_id, type(self).__name__)
        failed = FailedKeys(failed_keys)
        io_config = io_config or self._resolve_io_config(config, **kwargs)
        common = dict(correlation_id=ctx.correlation_id, io_config=io_config,
                      tenant_id=ctx.tenant_id, message_log=messages.entries)
        # io_config travels as the gate's own argument; passing it again inside the
        # keywords raised "multiple values for argument 'io_config'" (a defect since v1.1)
        gate_kw = {k: v for k, v in common.items() if k != 'io_config'}
        gov_engine = config.get('governance_engine')
        gov_engine = gov_engine if isinstance(gov_engine, BaseGovernanceFramework) else None
        allowed = getattr(self, 'allowed_tools', None)
        name = getattr(self, 'agent_name', type(self).__name__)
        if allowed is None and gov_engine is not None and gov_engine.tool_policy:
            # v1.2: the engine's per-agent tool policy. v1.22.0 (E2A-068): where a policy exists, an agent
            # that it does not name (a new one, or a misspelled entry) gets no tool
            allowed = gov_engine.tool_policy.get(name, ())
        trajectory = state.setdefault('trajectory', [])        # v1.9.0 (EV-01): the path of the run
        io_read = ReadAccess(ctx, config, allowed=allowed, messages=messages, trajectory=trajectory)
        io_modify = ModifyAccess(ctx, config, allowed=allowed, messages=messages, trajectory=trajectory)

        def hook(name, step, legacy_args, legacy_kwargs, **available):
            # v1.3: every hook declares the v1.2 parameters (checked when the class is defined)
            return call_hook(getattr(self, name), step, available)

        start, tokens_before = time.time(), self.__tokens_in(state)
        try:
            # screening stages (capacity, budget, sandbox, firewall) before anything reads the
            # request; deciding stages (approval) after _prepare has read the facts they need
            if gov_engine:
                state = gov_engine.enforce_governance_gate(state, io_config, config, ctx=ctx, messages=messages,
                                                           phase='screen', **gate_kw, **kwargs)
            call_hook(self._prepare, 'prepare', dict(state=state, ctx=ctx, io_read=io_read, agent_log=messages))
            if gov_engine:
                state = gov_engine.enforce_governance_gate(state, io_config, config, ctx=ctx, messages=messages,
                                                           phase='decide', **gate_kw, **kwargs)
            hook('_apply_policy', 'apply_policy', (state, config), dict(common, **kwargs),
                 state=state, ctx=ctx, io_read=io_read, agent_log=messages, failed_keys=failed)
            prompt = hook('_build_messages', 'build_messages', (state, config), dict(common, **kwargs),
                          state=state, ctx=ctx)
            accepted, response = True, None
            if prompt is not None:
                if isinstance(prompt, PreparedResponse):
                    if type(self)._act is not BaseAgent._act or type(self)._confirm is not BaseAgent._confirm:
                        raise ValueError('Prepared responses require a read-only agent')
                    response = {'text': prompt.text, 'status': 'SUCCESS'}
                    expired = ctx.expired()
                    if prompt.refused or expired:
                        response = {'text': '', 'status': 'REFUSED',
                                    'refusal': {'reason': 'deadline' if expired else 'prepared refusal'}}
                    messages.info('evaluate_prepared_response')
                else:
                    self.__require_model_hooks()
                    self.__require_approved_content(state)
                    response = self._infer(prompt, config, **common, **kwargs)
                    tokens_used = self.__track_usage(prompt, response, config, **kwargs)
                    state['cumulative_tokens_used'] = state.get('cumulative_tokens_used', 0) + tokens_used
                refused = isinstance(response, dict) and response.get('status') == 'REFUSED'
                if refused:                  # v1.6.0: a model refusal goes straight to the fallback
                    state['model_refusal'] = response.get('refusal') or {}
                    messages.warn('model_refused', **{k: v for k, v in state['model_refusal'].items() if v})
                threshold = float(resolve_config('min_confidence', config, kwargs))
                evaluated = as_outcome(0.0 if refused else hook(
                    '_evaluate_output', 'evaluate_output', (response, state, config),
                    dict(common, **kwargs), response=response, state=state, ctx=ctx, agent_log=messages),
                    threshold, name)
                if isinstance(prompt, PreparedResponse) and not refused and ctx.expired():
                    refused = True
                    evaluated = as_outcome(0.0, threshold, name)
                    evaluated.passed = False
                    evaluated.reason = 'deadline expired during evaluation'
                if refused and not evaluated.reason:
                    evaluated.reason = 'model refusal'
                confidence = evaluated.score
                # v1.9.0 (EV-01): one shape for every evaluation, in the state and the message log
                state['eval_outcome'] = evaluated.to_dict()
                messages.info('evaluation', **{'eval.score': evaluated.score, 'eval.threshold': threshold,
                                               'eval.grader': evaluated.grader,
                                               'eval.fallback': refused or confidence < threshold})
                if refused or confidence < threshold:
                    accepted = False
                    response = hook('_fallback', 'fallback', (state, config), dict(common, **kwargs),
                                    state=state, ctx=ctx, agent_log=messages)
                state['evaluation'] = 'ACCEPTED' if accepted else 'FALLBACK'   # a fallback ends a workflow (note 05)
                span.set_attributes({'e2a.evaluation': state['evaluation'], 'e2a.eval.score': evaluated.score})
            if accepted:
                if ctx.expired():
                    outcomes = []
                    messages.warn('act_skipped_deadline')
                    if type(self)._act is not BaseAgent._act:
                        state['outcome'] = PhysicalOutcome.NOT_COMMITTED.value
                else:
                    try:
                        outcomes = call_hook(self._act, 'act', dict(state=state, ctx=ctx, io_modify=io_modify,
                                                                    agent_log=messages, failed_keys=failed)) or []
                    except DehydrationInterrupt as pause:
                        # v1.20.1 (E2A-026): resume() runs a paused step again from its start, so a pause
                        # after an effect would repeat it. The approval belongs before the call or in a later step
                        if io_modify.recorded_outcome() in (None, PhysicalOutcome.NOT_COMMITTED):
                            raise
                        raise RuntimeError(f'{name} paused after a material call; ask for the approval before the '
                                           f'call, or in a later step') from pause
                outcome = call_hook(self._confirm, 'confirm', dict(state=state, ctx=ctx, io_read=io_read,
                                                                   outcomes=list(outcomes), agent_log=messages))
                if outcome is not None:
                    state['outcome'] = PhysicalOutcome(outcome).value
                    span.set_attributes({'e2a.outcome': state['outcome']})
                    if state['outcome'] == PhysicalOutcome.UNKNOWN.value:
                        span.record_error('UNKNOWN', 'the outcome of a material call is unknown')
            if prompt is None:   # a deterministic agent: its steps may set state['response']
                response = state.get('response')
            if gov_engine:
                response = gov_engine.redact_response(state, response, config, ctx=ctx, messages=messages,
                                                      **common, **kwargs)
            state['response'] = response
            span.set_attributes({'e2a.status': 'SUCCESS'})
        except DehydrationInterrupt:
            raise  # re-raised unchanged; BaseWorkflow.execute() catches it
        except Exception as e:
            span.set_attributes({'e2a.status': 'FAILED'})
            span.record_error(type(e).__name__, str(e))
            # v1.20.1 (E2A-026): the step failed after its material calls: what they recorded still counts
            recorded = io_modify.recorded_outcome()
            if recorded is not None:
                state['outcome'] = recorded.value
            if isinstance(e, GovernanceRefusal):        # v1.2: typed, so callers can tell a refusal from a bug
                state['refusal'] = {'code': e.code, 'stage': e.stage, 'reason': e.reason, 'retryable': e.retryable}
                messages.warn('governance_refusal', code=e.code, stage=e.stage)
            # v1.9.0 (E2A O-3, family X-9): the workflow settles the claim from this, so a refusal that
            # says it is not retryable, or a deterministic error, is not retried
            state['failure'] = {'error': type(e).__name__, 'retryable': is_retryable(e)}
            failed.add(ctx.idempotency_key or ctx.correlation_id)
            hook('_handle_error', 'handle_error', (e, state, config),
                 dict(correlation_id=ctx.correlation_id, message_log=messages.entries,
                      failed_keys=failed.keys, **kwargs),
                 error=e, state=state, ctx=ctx, agent_log=messages, failed_keys=failed)
        latency = time.time() - start
        trajectory.append({'kind': 'agent', 'agent': name, 'evaluation': state.get('evaluation'),
                           'score': (state.get('eval_outcome') or {}).get('score'),
                           'failed': 'failure' in state, 'latency_ms': round(latency * 1000, 1)})
        max_latency = resolve_config('max_latency', config, kwargs)
        self._log(messages.entries, ctx.correlation_id, 'INFO', 'agent_run_complete',
                   latency=round(latency, 3),           # this agent's own tokens (v1.24.0, E2A-075)
                   tokens_used=max(0, self.__tokens_in(state) - tokens_before))
        state['tenant_id'] = ctx.tenant_id            # mirrored into the state for callers that read it
        state['correlation_id'] = ctx.correlation_id
        if latency > max_latency:
            # v1.1.2: recorded, not raised. The run has finished and may have committed
            # a material effect; raising now would report a committed outcome as a
            # failure. Enforcement before effects is the job of the request deadline.
            state['slo_breached'] = {'latency': round(latency, 3), 'max_latency': max_latency}
            self._log(messages.entries, ctx.correlation_id, 'WARN', 'agent_latency_slo_breached',
                      latency=round(latency, 3), max_latency=max_latency)
        return state

    # ---- v1.2 steps with defaults (a v1.1 agent never notices them)
    @accepts_old_names
    def _prepare(self, state, ctx, io_read, agent_log):
        """Read facts or retrieve before the prompt is built. No side effects."""
        return None

    @accepts_old_names
    def _act(self, state, ctx, io_modify, agent_log, failed_keys):
        """Execute material effects through io_modify; return the tools' typed results."""
        return []

    @accepts_old_names
    def _confirm(self, state, ctx, io_read, outcomes, agent_log):
        """Confirm physical truth. Default: the tools' typed outcomes decide; UNKNOWN wins
        over NOT_COMMITTED, which wins over COMMITTED; no outcomes, no verdict."""
        if not outcomes:
            return None
        kinds = {PhysicalOutcome(o.get('outcome') if isinstance(o, dict) else o) for o in outcomes}
        for kind in (PhysicalOutcome.UNKNOWN, PhysicalOutcome.NOT_COMMITTED):
            if kind in kinds:
                return kind
        return PhysicalOutcome.COMMITTED

    @abstractmethod
    def _build_messages(self, state, config=None, **kwargs):
        """kwargs: prompt_template, role"""
 
    def _apply_policy(self, state=None, ctx=None, **kwargs):
        """Default (v1.2): no agent-specific policy; the governance stages still run.
        v1.1 kwargs: retry_policy, circuit_breaker_config. Fallback path,
        used only when no governance_engine is configured — the
        preferred, centrally-enforced path is
        BaseGovernanceFramework.enforce_governance_gate(). This is also
        where _resolve_tool_call() is invoked if the agent decides a
        tool needs to run — see the Tool Routing section."""
 
    # No LLM dispatch lives here: the model call is delegated to
    # config['llm_service'] (a BaseLLMAgentService) through the
    # mixin's _infer().
 
    def __require_model_hooks(self) -> None:
        """v1.24.0 (E2A-079): before the model is called, not after it was paid for. _fallback is needed
        too: a model refusal and a low score both end there."""
        missing = [name for name in ('_evaluate_output', '_fallback')
                   if getattr(getattr(self, name), '__func__', None) is getattr(BaseAgent, name)]
        if missing:
            raise NotImplementedError(f"{type(self).__name__} has a model step: implement {' and '.join(missing)}")

    def __require_approved_content(self, state) -> None:
        """v1.26.0: nobody has seen what the model is about to answer, so an approval cannot cover it.
        state['approval_granted'] is trusted here: only resume() sets it."""
        if state.get('approval_granted') and self.act_uses_model_output and type(self)._act is not BaseAgent._act:
            raise GovernanceRefusal(
                f'{type(self).__name__} calls a model after the approval and then acts: the approver has not seen '
                f'what it will do. Propose in one step and post in a later step without a model, or set '
                f'act_uses_model_output = False when _act() takes nothing from the answer',
                'approval', code='MODEL_AFTER_APPROVAL', retryable=False)

    @staticmethod
    def __tokens_in(state) -> float:
        total = state.get('cumulative_tokens_used')
        return total if isinstance(total, (int, float)) else 0

    def __track_usage(self, messages, response, config=None, **kwargs) -> int:
        """Base-owned, never overridden. Prefers an actual token count
        from the LLM provider's response metadata; falls back to a
        ~4-chars/token estimate over the outbound messages when a
        provider doesn't report usage."""
        reported = (response or {}).get('metadata', {}).get('tokens_used')
        if reported is not None:
            return reported
        char_count = sum(len(str(m)) for m in (messages or []))
        return max(1, char_count // 4)
 
    def _evaluate_output(self, response=None, state=None, ctx=None, **kwargs):
        """Return float [0.0-1.0]. kwargs: min_confidence. Required only for an agent
        with a model step (v1.2: a deterministic agent's _build_messages returns None)."""
        raise NotImplementedError(f'{type(self).__name__} has a model step: implement _evaluate_output')

    def _fallback(self, state=None, ctx=None, **kwargs):
        """kwargs: fallback_model, cache_key. Required only for an agent with a model step."""
        raise NotImplementedError(f'{type(self).__name__} has a model step: implement _fallback')

    @accepts_old_names
    def _handle_error(self, error=None, state=None, ctx=None, agent_log=None, failed_keys=None, **kwargs):
        """Default (v1.2): record the error in state['errors'] and in the agent log; the run
        does not raise. v1.1: appends to failed_keys via kwargs['failed_keys']."""
        if state is not None:
            state.setdefault('errors', []).append(str(error))
        if isinstance(agent_log, MessageLog):
            agent_log.error('agent_error', error=str(error), error_type=type(error).__name__)
 
# ======================================================================
# LLMOnlyAgent — abstract peer to BaseAgent, BaseRAGPipeline, and
# BaseToolService above, for intents that need only the model itself.
# Subclass this directly (see multimodal_orchestrator.py for a
# reference implementation, GenericLLMOnlyAgent).
# ======================================================================
 
class LLMOnlyAgent(ABC, _PropagationMixin):
    """Abstract peer to BaseAgent, BaseRAGPipeline, and BaseToolService —
    for intents that need only the model itself: no tool call, no
    retrieval. Kept as its own abstract line rather than a BaseAgent
    subclass because its public contract dispatches on modality (text,
    audio, image, document) to a distinct abstract handler per
    modality before a single prompt is ever built — the same reason
    BaseRAGPipeline is its own abstract class beside BaseAgent instead
    of a subclass of it. run() has the same public shape as
    BaseAgent.run() — propagation fields in, confidence-checked
    response out — so a concrete subclass slots into an agent_registry
    and is returned by _get_agent() exactly like a BaseAgent subclass
    would be, without inheriting from it. Subclass this directly for
    any concrete multimodal agent; never modify this class itself."""
 
    def run(self, state, config=None, correlation_id=None, io_config=None,
            idempotency_key=None, tenant_id=None, message_log=None,
            failed_keys=None, **kwargs) -> Dict[str, Any]:
        """Public entry point: detect the modality, call its _handle_* hook, evaluate the answer, and use
        _fallback() below min_confidence. The answer is in state['response']. An error goes to failed_keys and
        _handle_error(); it is not raised."""
        config = config or {}
        correlation_id = correlation_id or state.get(
            "correlation_id", str(uuid.uuid4()))
        io_config = io_config or self._resolve_io_config(config, **kwargs)
        message_log = message_log if message_log is not None else []
        failed_keys = failed_keys if failed_keys is not None else []
        tenant_id = tenant_id or state.get("tenant_id")
        common = dict(correlation_id=correlation_id, io_config=io_config,
                      tenant_id=tenant_id, message_log=message_log)
        try:
            modality = self._detect_modality(state, config, **kwargs)
            handler = {
                "TEXT": self._handle_text,
                "AUDIO": self._handle_audio,
                "IMAGE": self._handle_image,
                "DOCUMENT": self._handle_document,
            }[modality]
            response = handler(state, config, **common, **kwargs)
            confidence = self._evaluate_output(
                response, state, config, **common, **kwargs)
            min_conf = resolve_config('min_confidence', config, kwargs)
            if not confidence >= min_conf:          # also when the score is NaN
                response = self._fallback(state, config, **common, **kwargs)
            state["response"] = response
        except Exception as e:
            failed_keys.append(idempotency_key or correlation_id)
            self._handle_error(e, state, config, correlation_id=correlation_id,
                                message_log=message_log,
                                failed_keys=failed_keys, **kwargs)
        state["tenant_id"] = tenant_id
        state["correlation_id"] = correlation_id
        return state
 
    @abstractmethod
    def _detect_modality(self, state, config=None, **kwargs) -> str:
        """Return one of 'TEXT', 'AUDIO', 'IMAGE', 'DOCUMENT'."""
 
    @abstractmethod
    def _handle_text(self, state, config=None, **kwargs) -> Dict[str, Any]:
        """Compose the prompt from state directly and call the model."""
 
    @abstractmethod
    def _handle_audio(self, state, config=None, **kwargs) -> Dict[str, Any]:
        """Transcribe state['audio_uri'], then call the model. kwargs:
        stt_provider, max_audio_duration_seconds."""
 
    @abstractmethod
    def _handle_image(self, state, config=None, **kwargs) -> Dict[str, Any]:
        """Call a vision-capable model with state['image_uri'] directly —
        no transcription/extraction step, unlike audio and document."""
 
    @abstractmethod
    def _handle_document(self, state, config=None, **kwargs) -> Dict[str, Any]:
        """Extract state['document_uri'], then call the model. kwargs:
        document_extractor, max_document_pages."""
 
    def _select_model(self, modality, config=None, **kwargs) -> str:
        """PROTECTED, concrete — same registry-resolution pattern as
        _get_tool_service(): a config-driven lookup, resolved by
        modality, never an if/elif chain, so adding a model is a
        config change, not code. Available to every _handle_*
        implementation a subclass writes:
        {'TEXT': 'anthropic.claude-sonnet-4-6', 'IMAGE': 'anthropic.
         claude-sonnet-4-6', 'AUDIO': 'amazon.titan-text-express-v1',
         'DOCUMENT': 'anthropic.claude-sonnet-4-6', 'default': '...'}"""
        registry = resolve_config('model_capability_registry', config, kwargs)
        return registry.get(modality, registry.get(
            'default', resolve_config('model_id', config, kwargs)))
 
    # No _llm_call here: every _handle_* implementation reaches the
    # model with self._infer(messages, config, model_id=self._select_model(
    # modality, config, **kwargs), **common) — delegated to
    # config['llm_service'] (BaseLLMAgentService).
 
    @abstractmethod
    def _evaluate_output(self, response, state, config=None, **kwargs) -> float:
        """Return float [0.0-1.0]. kwargs: min_confidence"""
 
    @abstractmethod
    def _fallback(self, state, config=None, **kwargs):
        """kwargs: fallback_model, cache_key"""
 
    @abstractmethod
    def _handle_error(self, error, state, config=None, **kwargs):
        """Appends to failed_keys via kwargs['failed_keys'].append(...)"""
