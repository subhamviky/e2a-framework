# e2a_cqrs_base.py — E2A Architecture Framework Scaffold, Deterministic CQRS Profile
# Drop into src/ or framework/. Import and subclass. Never modify directly.
# Companion to e2a_base.py (agentic profile) — reuses the same propagation
# contract and single-entry-point rule; replaces BaseWorkflow/BaseAgent with
# BaseOrchestrator/BaseCommandService/BaseQueryService for deterministic,
# non-LLM request paths.

import copy
import os
import json
import uuid
import time
import hashlib
import logging
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional, Type
from pydantic import BaseModel, ValidationError
from e2a_base import (resolve_config,   # central config registry (E2A_CONFIG) — shared with the agentic profile
                      Deadline, ClaimStatus, BaseIdempotencyStore, BaseCacheStore,
                      BaseTransactionalStore, ConcurrencyConflict, CommitResult,
                      PhysicalOutcome, _DETERMINISTIC_ERRORS,   # shared concurrency contracts
                      DehydrationInterrupt, NFRViolationError)   # v1.20.0: one definition for both profiles
from e2a.observability import BaseObservability as _AgenticObservability
from e2a.ports import (BaseCheckpointStore, approval_expiry, complete_claim, decision_reason, expire_checkpoint,
                       save_checkpoint)
from e2a.workflows import ResumeRefused

logging.basicConfig(level=logging.INFO)



# ==================================================
# 1. Shared Propagation Helpers
# ==================================================
class _PropagationMixin:
    """Shared, base-owned helpers for cross-class state threading. Identical
    to the agentic profile's mixin — observability is not handled here, it is
    migrated to BaseObservability below."""

    def _resolve_io_config(self, config=None, **kwargs):
        config = config or {}
        prefix = resolve_config('io_config_prefix', config, kwargs)
        return {k: v for k, v in config.items() if k.startswith(prefix)}

    def _log(self, message_log, correlation_id, level, event, **fields):
        if message_log is None:
            return
        message_log.append({
            'timestamp': time.time(), 'correlation_id': correlation_id,
            'level': level, 'event': event,
            'class': type(self).__name__, **fields,
        })

    def _send_to_dlq(self, failed_keys, config=None, **kwargs):
        config = config or {}
        queue_url = resolve_config('dlq_queue_url', config, kwargs)
        if queue_url and failed_keys:
            logging.warning(f'DLQ dispatch -> {queue_url}: {failed_keys}')

    def _commit_gate(self, key, failed_keys, config=None, **kwargs):
        """Base-owned commit gate. Enforces batch isolation and a cheap,
        ADVISORY Optimistic Concurrency fast-fail via expected_version. The
        authority for competing writers is the store's atomic conditional
        commit (BaseTransactionalStore.put_if_version), driven from
        BaseCommandService._commit_versioned()."""
        config = config or {}
        enabled = kwargs.get('commit_gate_enabled', config.get('commit_gate_enabled', True))
        if not enabled:
            return True
        if key in (failed_keys or []):
            return False
        expected_version = kwargs.get('expected_version')
        if expected_version is not None:
            actual_version = kwargs.get('actual_version_lookup', lambda k, c: expected_version)(key, config)
            if expected_version != actual_version:
                return False  # OCC collision
        return True


# ==================================================
# 2. Foundation Classes (Observability, Governance) — CQRS profile
# ==================================================
class BaseObservability(ABC):
    """Template method abstract class for CQRS Service Telemetry. Same
    abstract-class contract as the agentic profile's BaseObservability
    (_ship_logs / _emit_metrics / _export_traces remain the three hooks a
    subclass must implement) — only the derived metrics change, since token
    usage has no meaning on a request path with no LLM call."""

    def record_telemetry(self, message_log: List[dict], correlation_id: str,
                          config: Dict[str, Any] = None, **kwargs) -> None:
        config = config or {}
        enriched_logs = []
        for entry in (message_log or []):
            enriched_entry = {
                **entry,
                'correlation_id': correlation_id,
                'tenant_id': kwargs.get('tenant_id', 'UNKNOWN_TENANT'),
                'host_epoch_ms': int(time.time() * 1000),
                'framework_version': 'e2a-cqrs-v1.0',
            }
            enriched_logs.append(enriched_entry)

        extracted_metrics = self.__extract_metrics(enriched_logs)
        try:
            self._ship_logs(enriched_logs, config, **kwargs)
            if extracted_metrics:
                self._emit_metrics(extracted_metrics, config, **kwargs)
            self._export_traces(correlation_id, enriched_logs, config, **kwargs)
        except Exception as e:
            logging.error(f"Telemetry dispatch failed for {correlation_id}: {str(e)}")
            for log in enriched_logs:
                logging.info(log)

    def __extract_metrics(self, enriched_logs: List[dict]) -> Dict[str, float]:
        # CQRS-relevant counters, derived from BaseOrchestrator/BaseCommandService/
        # BaseQueryService's _log() events — no token/cost metrics on this profile.
        metrics = {
            'command_count': 0, 'query_count': 0,
            'cache_hit_count': 0, 'cache_miss_count': 0,
            'error_count': 0,
        }
        for log in enriched_logs:
            event = log.get('event')
            if log.get('level') == 'ERROR':
                metrics['error_count'] += 1
            if event == 'routing_to_command_service':
                metrics['command_count'] += 1
            elif event == 'routing_to_query_service':
                metrics['query_count'] += 1
            elif event == 'query_cache_hit':
                metrics['cache_hit_count'] += 1
            elif event == 'query_cache_miss':
                metrics['cache_miss_count'] += 1
        return metrics

    @abstractmethod
    def _ship_logs(self, enriched_logs: List[dict], config: Dict[str, Any], **kwargs):
        pass

    @abstractmethod
    def _emit_metrics(self, metrics: Dict[str, float], config: Dict[str, Any], **kwargs):
        pass

    @abstractmethod
    def _export_traces(self, correlation_id: str, logs: List[dict], config: Dict[str, Any], **kwargs):
        pass


class BaseGovernanceFramework(ABC):
    """Template method abstract class for Deterministic Service Governance:
    tenant quota enforcement, an injection/PII semantic firewall on inbound
    Command/Query payloads, isolation for Command handlers that call external
    APIs, and circuit breaking on downstream failures. This replaces the
    agentic profile's AI Safety/Economics framing (LLM token budgets, MCP
    tool sandboxing) with the equivalent deterministic-service concerns."""

    def enforce_governance_gate(self, state: Dict[str, Any], io_config: Dict[str, Any],
                                config: Dict[str, Any] = None, **kwargs) -> Dict[str, Any]:
        config = config or {}
        self.__enforce_tenant_quota(state, io_config, config)

        # v1.22.0 (E2A-009): approved comes from BaseOrchestrator.resume(), never from the request
        approved = bool(kwargs.pop('approved', False))
        if not approved and (state.get('requires_manual_approval') or self._requires_approval(state, config, **kwargs)):
            self.__trigger_dehydration(state, config, **kwargs)

        if state.get('pending_external_call'):
            self._verify_sandbox_profile(config, **kwargs)

        state = self._execute_semantic_firewall(state, config, **kwargs)
        return state

    def _requires_approval(self, state: Dict[str, Any], config: Dict[str, Any], **kwargs) -> bool:
        """Hook (v1.22.0): does the policy want a person to approve this command? Decide from the
        business content and your configuration, for example amount > limit. The request can ask
        for an approval (requires_manual_approval), but it cannot decline one. Default: False."""
        return False

    def __enforce_tenant_quota(self, state: Dict[str, Any], io_config: Dict[str, Any],
                               config: Dict[str, Any] = None) -> None:
        # Deterministic-service equivalent of the agentic profile's token
        # budget: a per-tenant request quota over a rolling window, protecting
        # shared Tier 2/Tier 3 capacity rather than LLM spend. The edge counts
        # the requests and owns the window; this only compares.
        # v1.28.0 (E2A-097): io_config only carries io_-prefixed keys, so the
        # limit is also read from config. Before, it never arrived here.
        io_config, name = io_config or {}, 'max_requests_per_window'
        nested = io_config.get('io_config')
        given = [io_config.get(name), io_config.get(f'io_{name}'),
                 nested.get(name) if isinstance(nested, dict) else None, resolve_config(name, config)]
        max_quota = next((limit for limit in given if limit is not None), None)
        if max_quota is None:
            return
        limit = self.__number(max_quota)
        if limit != limit:                                   # NaN: not a number
            raise NFRViolationError(f'Tenant request quota: {name} is not a number: {max_quota!r}')
        used = state.get('cumulative_requests_in_window')
        if used is None:
            logging.warning('%s: %s is set, but the request has no cumulative_requests_in_window: the quota is '
                            'not checked', type(self).__name__, name)
            return
        count = self.__number(used)
        if not 0 <= count:
            raise NFRViolationError('Tenant request quota: cumulative_requests_in_window is not a count')
        if count >= limit:
            raise NFRViolationError(
                f"Tenant request quota exhausted. "
                f"Used {count:g}, Limit {limit:g}")

    @staticmethod
    def __number(value: Any) -> float:
        """The number, also when it stands in a text; NaN for anything else."""
        try:
            return float('nan') if isinstance(value, bool) else float(value)
        except (TypeError, ValueError, OverflowError):
            return float('nan')

    def __trigger_dehydration(self, state: Dict[str, Any], config: Dict[str, Any], **kwargs) -> None:
        correlation_id = kwargs.get('correlation_id', state.get('correlation_id'))
        tenant_id = kwargs.get('tenant_id', state.get('tenant_id'))
        self._dehydrate_state_to_perimeter(state, correlation_id, tenant_id, config)
        raise DehydrationInterrupt(f"State {correlation_id} dehydrated. Awaiting webhook.")

    @abstractmethod
    def _execute_semantic_firewall(self, state: Dict[str, Any], config: Dict[str, Any], **kwargs) -> Dict[str, Any]:
        """Inspect the raw Command/Query payload for injection patterns and
        redact PII before it reaches business logic."""
        pass

    @abstractmethod
    def _verify_sandbox_profile(self, config: Dict[str, Any], **kwargs) -> None:
        """Assert a Command handler's downstream external-API call executes
        inside an isolated network/IAM boundary (dedicated egress security
        group, scoped credential) before that call is made."""
        pass

    @abstractmethod
    def _circuit_breaker(self, failures: int, config: Dict[str, Any], **kwargs) -> bool:
        """Trip on repeated downstream failures (outbox commit, read-replica
        connection, external API call) and short-circuit further attempts."""
        pass

    @abstractmethod
    def _dehydrate_state_to_perimeter(self, state: Dict[str, Any], correlation_id: str,
                                      tenant_id: str, config: Dict[str, Any]) -> None:
        pass


# ==================================================
# 3. Validation (Tier 1 Edge) — reused unmodified from the agentic profile
# ==================================================
class ValidationResult(dict):
    """Thin dict subclass for HTTP 400 serializable validation returns."""
    pass


class BaseValidationService(ABC, _PropagationMixin):
    validator_registry: Dict[str, Any] = {}

    def validate(self, agent_name: str, state: Dict[str, Any],
                 config: Dict[str, Any] = None, correlation_id: str = None,
                 **kwargs) -> 'ValidationResult':
        config = config or {}
        correlation_id = correlation_id or state.get('correlation_id', str(uuid.uuid4()))
        validator = self._resolve_validator(agent_name, config, **kwargs)

        if validator is None:
            strict = resolve_config('strict_mode', config, kwargs)
            if strict:
                return self.__build_result(False, [f'No validator registered for {agent_name}'], agent_name, correlation_id)
            return self.__build_result(True, [], agent_name, correlation_id)

        valid, errors = validator(state, config, **kwargs)
        return self.__build_result(valid, errors, agent_name, correlation_id)

    def _resolve_validator(self, agent_name, config=None, **kwargs):
        return self.validator_registry.get(agent_name)

    def __build_result(self, valid, errors, agent_name, correlation_id) -> 'ValidationResult':
        return ValidationResult(valid=valid, errors=errors, agent_name=agent_name, correlation_id=correlation_id)


# ==================================================
# 4. Orchestration (Tier 2 Compute) — BaseOrchestrator
# ==================================================
# written by a pause and by resume(); removed from every incoming request
_APPROVAL_FIELDS = ('approval_granted', 'approved_by', 'checkpoint_id', 'decision_reason')


class BaseOrchestrator(ABC, _PropagationMixin):
    """Tier 2 lifecycle manager. Replaces BaseWorkflow: routes to
    BaseCommandService or BaseQueryService instead of a BaseAgent, and never
    issues an LLM call."""

    def execute(self, state: Dict[str, Any], config: Dict[str, Any] = None, **kwargs) -> Dict[str, Any]:
        """Public entry point. An approval in the request does not count: only resume() approves
        (v1.22.0, E2A-009)."""
        given = [name for name in _APPROVAL_FIELDS if state.pop(name, None)]
        if 'approval_granted' in given:
            logging.warning('%s: approval_granted in the request is ignored; only resume() approves',
                            type(self).__name__)
        return self.__run(state, config, kwargs)

    def resume(self, checkpoint_id: str, decision: Dict[str, Any], config: Dict[str, Any] = None,
               tenant_id: str = None, **kwargs) -> Dict[str, Any]:
        """Public entry point (v1.22.0, E2A-009): decide a command that waits for approval, as
        BaseWorkflow.resume() does. decision = {'approved': bool, 'decided_by': str,
        'reason': str (optional)}. The checkpoint
        belongs to this tenant and is decided exactly once; the decider is not the requester. An
        approved command runs from its start with the stored request, under its original key. A
        rejected one runs nothing. Needs config['checkpoint_store'] (a BaseCheckpointStore).
        Raises ResumeRefused (code UNKNOWN_CHECKPOINT | ALREADY_DECIDED | APPROVAL_EXPIRED |
        DECIDER_REFUSED)."""
        config = config or {}
        if not tenant_id:
            raise ValueError('resume(): a tenant_id is required')
        store = config.get('checkpoint_store')
        if not isinstance(store, BaseCheckpointStore):
            raise ValueError('resume() needs config["checkpoint_store"] (a BaseCheckpointStore)')
        checkpoint = store.load(checkpoint_id, config, tenant_id=tenant_id)
        if checkpoint is None:
            raise ResumeRefused(f'no checkpoint {checkpoint_id} for this tenant', 'resume', code='UNKNOWN_CHECKPOINT')
        if checkpoint['status'] not in ('PENDING', 'EXPIRED'):
            raise ResumeRefused(f'checkpoint {checkpoint_id} was already decided', 'resume', code='ALREADY_DECIDED')
        reason = decision_reason(decision)
        if expire_checkpoint(store, checkpoint, config):
            raise ResumeRefused(f'the time to decide checkpoint {checkpoint_id} is over', 'resume',
                                code='APPROVAL_EXPIRED')
        if not self._authorize_decision(checkpoint, decision, config, **kwargs):
            raise ResumeRefused('the decider may not decide this checkpoint' + (
                '' if checkpoint.get('requested_by') else
                ': the request named no requester (requested_by or user_id), so four eyes cannot be checked'),
                'resume', code='DECIDER_REFUSED')
        approved = decision.get('approved') is True
        if not store.decide(checkpoint_id, 'APPROVED' if approved else 'REJECTED', decision.get('decided_by'),
                            config, tenant_id=tenant_id, **reason):
            raise ResumeRefused(f'checkpoint {checkpoint_id} was decided concurrently', 'resume',
                                code='ALREADY_DECIDED')
        state = dict(checkpoint['state'], tenant_id=tenant_id, checkpoint_id=checkpoint_id,
                     approved_by=decision.get('decided_by'))
        if not approved:
            state.pop('approved_by')
            state.update(status='REJECTED', message_log=[], failed_keys=[], **reason)
            return state
        return self.__run(state, config, dict(kwargs, idempotency_key=checkpoint['idempotency_key']), approved=True)

    def _authorize_decision(self, checkpoint: Dict[str, Any], decision: Dict[str, Any],
                            config: Dict[str, Any] = None, **kwargs) -> bool:
        """Hook (v1.22.0): may this decider decide? Default: a named person who is not the requester."""
        decider, requester = decision.get('decided_by'), checkpoint.get('requested_by')
        return bool(decider) and bool(requester) and decider != requester

    def __check_engines(self, config):
        """v1.22.0 (E2A-057): an engine of another class was skipped without a word, and with it the
        approval, the audit log or the protection against repeats."""
        for name, kinds in (('governance_engine', (BaseGovernanceFramework,)),
                            ('observability_engine', (BaseObservability, _AgenticObservability)),
                            ('idempotency_store', (BaseIdempotencyStore,)),
                            ('checkpoint_store', (BaseCheckpointStore,))):
            engine = config.get(name)
            if engine is not None and not isinstance(engine, kinds):
                raise TypeError(f"config['{name}'] is a {type(engine).__module__}.{type(engine).__qualname__}, not a "
                                f"{kinds[0].__module__}.{kinds[0].__name__}: this profile would ignore it")

    def __checkpoint(self, request, state, ctx, reason, config):
        store = config.get('checkpoint_store')
        if store is None:
            logging.warning('%s: paused for approval without config["checkpoint_store"]: the command cannot be '
                            'resumed', type(self).__name__)
            return
        requester = request.get('requested_by', request.get('user_id'))
        if not requester:
            logging.warning('%s: paused for approval without requested_by or user_id: the default four-eyes '
                            'check will refuse every decision', type(self).__name__)
        # v1.23.0 (E2A-013): the same command sent again while it waits keeps its one approval task
        now = time.time()
        state['checkpoint_id'] = save_checkpoint(
            store, {'tenant_id': ctx['tenant_id'], 'status': 'PENDING', 'step': None,
                    'state': request, 'idempotency_key': ctx['idempotency_key'],
                    'correlation_id': ctx['correlation_id'], 'requested_by': requester, 'reason': reason,
                    'created_at': now, 'expires_at': approval_expiry(config, now)},
            [ctx['idempotency_key'], None, self._request_fingerprint(request, config), requester], config)

    def __run(self, state, config, kwargs, approved=False):
        config = config or {}
        self.__check_engines(config)
        tenant_id = state.get('tenant_id')
        if not tenant_id:
            raise ValueError('state["tenant_id"] is required')

        correlation_id = kwargs.get('correlation_id', state.get('correlation_id', str(uuid.uuid4())))
        io_config = self._resolve_io_config(config, **kwargs)
        deadline = self.__resolve_deadline(config, kwargs)
        idempotency_key = self.__resolve_idempotency(state, config, **kwargs)

        message_log: List[dict] = []
        failed_keys: List[str] = []
        is_read = self._is_read_scenario(state, config)
        request, requested_outcome = state, state.get('outcome')     # the caller's word, not commit evidence
        stored = copy.deepcopy({k: v for k, v in state.items() if k not in ('message_log', 'failed_keys')}) \
            if config.get('checkpoint_store') is not None and not approved else None   # as it came in, for resume()

        common = dict(correlation_id=correlation_id, tenant_id=tenant_id,
                      io_config=io_config, idempotency_key=idempotency_key,
                      message_log=message_log, failed_keys=failed_keys, deadline=deadline)
        for _k in ('expected_version', 'fencing_token'):     # caller-supplied OCC / lease evidence
            _v = kwargs.get(_k, state.get(_k))
            if _v is not None:
                common[_k] = _v

        # Commands claim their idempotency key atomically; reads need no claim.
        store = config.get('idempotency_store')
        owned, dehydrated, last_error, conflicted, interrupted = False, False, None, False, False
        if not is_read and isinstance(store, BaseIdempotencyStore):
            claim = store.claim(
                idempotency_key, config, tenant_id=tenant_id, owner=correlation_id,
                fingerprint=self._request_fingerprint(state, config, **kwargs),
                lease_seconds=int(resolve_config('idempotency_lease_seconds', config, kwargs)),
                ttl_seconds=int(resolve_config('idempotency_ttl_seconds', config, kwargs)))
            if claim.status != ClaimStatus.CLAIMED:
                return self.__short_circuit(state, claim, message_log, correlation_id)
            owned = True

        try:
            gov_engine = config.get('governance_engine')
            if gov_engine and isinstance(gov_engine, BaseGovernanceFramework):
                gate_kw = {k: v for k, v in common.items() if k != 'io_config'}   # io_config goes by position
                state = gov_engine.enforce_governance_gate(state, io_config, config, **gate_kw,
                                                           **({'approved': True} if approved else {}))

            if is_read:
                self._log(message_log, correlation_id, 'INFO', 'routing_to_query_service')
                service = self._get_query_service(state.get('resource'), config)
                state = service.fetch(state, config, **common)
            else:
                self._log(message_log, correlation_id, 'INFO', 'routing_to_command_service')
                service = self._get_command_service(state.get('action'), config)
                state = service.mutate(state, config, **common)

        except DehydrationInterrupt as d:
            self._log(message_log, correlation_id, 'INFO', 'orchestrator_dehydrated', reason=str(d))
            self.__checkpoint(stored, state, common, str(d), config)
            state['status'] = 'AWAITING_WEBHOOK'
            dehydrated = True
        except ConcurrencyConflict as c:
            # A typed outcome, not a failure: nothing is dead-lettered. The
            # caller reloads and re-evaluates its preconditions.
            conflicted = True
            state['status'] = 'CONFLICT'
            state['conflict'] = str(c)
            self._log(message_log, correlation_id, 'WARN', 'concurrency_conflict', detail=str(c))
        except Exception as e:
            last_error = e
            failed_keys.append(idempotency_key)
            if getattr(e, 'physical_outcome', None) is not None:      # v1.20.2: failed after the save
                state['outcome'] = PhysicalOutcome(e.physical_outcome).value
            self._handle_error(e, state, config, **common)
        except BaseException:
            # v1.20.2 (E2A-037), as in BaseWorkflow since v1.8.0: cancelled or exiting. Whether the
            # command was saved is unknown, so the claim stays IN_PROGRESS until its lease ends, then
            # answers RECOVERY_REQUIRED
            interrupted = True
            raise
        finally:
            obs_engine = config.get('observability_engine')
            if isinstance(obs_engine, (BaseObservability, _AgenticObservability)):     # checked by __check_engines
                obs_engine.record_telemetry(message_log, correlation_id, config, tenant_id=tenant_id)
            else:
                for entry in message_log:
                    logging.info(entry)  # fallback
            if owned and not interrupted:
                committed = (state.get('outcome') == PhysicalOutcome.COMMITTED
                             and (state is not request or requested_outcome != PhysicalOutcome.COMMITTED))
                self.__settle_claim(store, idempotency_key, tenant_id, correlation_id, state,
                                    failed_keys, dehydrated or conflicted, last_error, config, committed)
            if failed_keys and not is_read:
                self._send_to_dlq(failed_keys, config)
            state['message_log'] = message_log
            state['failed_keys'] = failed_keys

        return state

    @abstractmethod
    def _is_read_scenario(self, state: Dict[str, Any], config: Dict[str, Any]) -> bool: pass
    @abstractmethod
    def _get_query_service(self, resource: str, config: Dict[str, Any]) -> 'BaseQueryService': pass
    @abstractmethod
    def _get_command_service(self, action: str, config: Dict[str, Any]) -> 'BaseCommandService': pass
    @abstractmethod
    def _generate_idempotency_key(self, state: Dict[str, Any], config: Dict[str, Any], **kwargs) -> str: pass
    @abstractmethod
    def _handle_error(self, error: Exception, state: Dict[str, Any], config: Dict[str, Any], **kwargs) -> None: pass

    def _request_fingerprint(self, state, config=None, **kwargs) -> str:
        """Stable hash of the command's business content; the same key with
        a different fingerprint is a CONFLICT, never a replay."""
        volatile = {'correlation_id', 'idempotency_key', 'message_log', 'failed_keys', 'deadline',
                    'status', 'result', 'outcome', 'conflict', 'cumulative_requests_in_window',     # v1.28.0: the edge counts on
                    *_APPROVAL_FIELDS}
        body = {k: v for k, v in state.items() if k not in volatile}
        return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()

    def _replayable_result(self, state, config=None, **kwargs) -> Dict[str, Any]:
        """What a duplicate caller receives on REPLAY (post-redaction)."""
        return {k: state[k] for k in ('result', 'outcome') if k in state}

    def __resolve_deadline(self, config, kwargs):
        d = kwargs.pop('deadline', None)
        if d is not None:
            return Deadline.coerce(d)
        secs = float(resolve_config('request_deadline_seconds', config, kwargs))
        return Deadline.after(secs) if secs > 0 else None

    def __resolve_idempotency(self, state, config=None, **kwargs) -> str:
        """Client key wins, else the subclass mints one. Only DERIVES the
        key; ownership is the atomic claim in execute()."""
        client_key = kwargs.get('idempotency_key', state.get('idempotency_key'))
        return client_key if client_key else self._generate_idempotency_key(state, config, **kwargs)

    def __short_circuit(self, state, claim, message_log, correlation_id):
        state['status'] = {ClaimStatus.REPLAY: 'REPLAYED', ClaimStatus.IN_PROGRESS: 'IN_PROGRESS',
                           ClaimStatus.CONFLICT: 'CONFLICT', ClaimStatus.RECOVERY_REQUIRED: 'RECOVERY_REQUIRED',
                           ClaimStatus.FAILED_FINAL: 'FAILED_FINAL'}[claim.status]
        state['idempotency_status'] = claim.status.value
        if claim.status == ClaimStatus.REPLAY and claim.result:
            state.update({k: v for k, v in claim.result.items() if k in ('result', 'outcome')})
            state['replayed'] = True
        self._log(message_log, correlation_id, 'INFO', 'idempotent_short_circuit', claim_status=claim.status.value)
        state['message_log'], state['failed_keys'] = message_log, []
        return state

    def __settle_claim(self, store, key, tenant_id, owner, state, failed_keys, released, error, config, committed=False):
        kw = dict(config=config, tenant_id=tenant_id, owner=owner)
        outcome = state.get('outcome')
        if released:
            store.fail(key, retryable=True, **kw)      # paused or conflicted: claimable again
        elif outcome == PhysicalOutcome.UNKNOWN:
            store.fail(key, retryable=False, outcome=PhysicalOutcome.UNKNOWN, **kw)
        elif committed:                                # a failure elsewhere never releases a committed key
            complete_claim(store, key, self._replayable_result(state, config), **kw)
        elif failed_keys:
            store.fail(key, retryable=not isinstance(error, _DETERMINISTIC_ERRORS), **kw)
        else:
            complete_claim(store, key, self._replayable_result(state, config), **kw)


# ==================================================
# 5. BaseCommandService — Write Path (Tier 2)
# ==================================================
class BaseCommandService(ABC, _PropagationMixin):
    input_dto_model: Type[BaseModel]
    output_dto_model: Type[BaseModel]

    def mutate(self, payload: Dict[str, Any], config: Dict[str, Any] = None, **kwargs) -> dict:
        config = config or {}
        key = kwargs.get('idempotency_key')
        failed_keys = kwargs.pop('failed_keys', [])   # popped: _commit_gate() takes it positionally
        message_log = kwargs.get('message_log', [])
        correlation_id = kwargs.get('correlation_id')
        start = time.time()

        try:
            validated_input = self.input_dto_model(**payload)
        except ValidationError as e:
            self._log(message_log, correlation_id, 'ERROR', 'dto_validation_failed', error=str(e))
            raise ValueError(f'Schema validation failed: {e}')

        if key and not self._commit_gate(key, failed_keys, config, **kwargs):
            self._log(message_log, correlation_id, 'WARN', 'commit_gate_rejected')
            return self.output_dto_model(status='blocked', reason='commit_gate_rejection').dict()

        deadline = Deadline.coerce(kwargs.get('deadline'))
        if deadline:
            deadline.check('command execution')
        processed_dto = self._execute_business_logic(validated_input, config, **kwargs)
        # Conditional commit BEFORE the outbox write: the store's atomic
        # compare-and-set is the authority; a loser raises ConcurrencyConflict.
        saved = self._commit_versioned(processed_dto, config, **kwargs)
        try:
            self._execute_outbox_commit(processed_dto, config, **kwargs)
        except Exception as e:
            if saved is not None:
                # v1.20.2 (E2A-038): the change is saved, its event may be missing: neither done nor
                # safe to repeat, so the key waits for reconciliation
                e.physical_outcome = PhysicalOutcome.UNKNOWN
            raise
        try:
            self._synchronize_cache(processed_dto, config, **kwargs)
        except Exception as e:
            # v1.20.2 (E2A-038): recorded, not raised. The command is saved and the cache only advises;
            # raising would release the key and run the command again. The old entry lives until its TTL
            self._log(message_log, correlation_id, 'ERROR', 'cache_sync_failed', error=str(e),
                      error_type=type(e).__name__)

        latency = time.time() - start
        max_latency = resolve_config('max_latency', config, kwargs, scope='CQRS')
        self._log(message_log, correlation_id, 'INFO', 'command_mutation_complete', latency=round(latency, 3))
        if latency > max_latency:
            # recorded, not raised: the command is saved, and raising would release its key for a repeat
            self._log(message_log, correlation_id, 'WARN', 'command_latency_slo_breached',
                      latency=round(latency, 3), max_latency=max_latency)
        return processed_dto.dict()

    def _entity_key(self, processed_dto: BaseModel, **kwargs) -> Optional[str]:
        """Protected hook: the durable key of the aggregate this command
        changes. Default None = no versioned aggregate, no conditional
        commit. A subclass returns the key to opt in to OCC."""
        return None

    def _commit_versioned(self, processed_dto: BaseModel, config: dict, **kwargs) -> Optional[CommitResult]:
        """Base-owned conditional commit through config['transactional_store']
        (a BaseTransactionalStore): put_if_version(expected_version). A
        CONFLICT or FENCED result raises ConcurrencyConflict — it is never
        silently overwritten and never retried blindly against new state. A
        store that can commit the aggregate and the outbox record in ONE
        transaction overrides this and folds _execute_outbox_commit in."""
        key = self._entity_key(processed_dto, **kwargs)
        store = (config or {}).get('transactional_store')
        if key is None or not isinstance(store, BaseTransactionalStore):
            return None
        expected = kwargs.get('expected_version', (config or {}).get('expected_version'))
        res = store.put_if_version(key, processed_dto.dict(), expected, config,
                                   fencing_token=kwargs.get('fencing_token'))
        if not res.committed:
            raise ConcurrencyConflict(
                f'{res.status}: {key!r} expected version {expected}, store has {res.current_version}')
        return res

    @abstractmethod
    def _execute_business_logic(self, validated_input: BaseModel, config: dict, **kwargs) -> BaseModel: pass
    @abstractmethod
    def _execute_outbox_commit(self, processed_dto: BaseModel, config: dict, **kwargs) -> None: pass
    @abstractmethod
    def _synchronize_cache(self, processed_dto: BaseModel, config: dict, **kwargs) -> None: pass


# ==================================================
# 6. BaseQueryService — Read Path (Tier 2 -> Tier 3 Cache-Aside)
# ==================================================
class BaseQueryService(ABC, _PropagationMixin):
    output_dto_model: Type[BaseModel]

    def fetch(self, query_params: Dict[str, Any], config: Dict[str, Any] = None, **kwargs) -> dict:
        config = config or {}
        tenant_id = kwargs.get('tenant_id')
        correlation_id = kwargs.get('correlation_id')
        message_log = kwargs.get('message_log', [])
        io_config = kwargs.get('io_config', {})
        start = time.time()

        deadline = Deadline.coerce(kwargs.get('deadline'))
        if deadline:
            deadline.check('query execution')
        cache_key = self._generate_cache_key(query_params, tenant_id)
        cache_store = config.get('cache_store')
        if isinstance(cache_store, BaseCacheStore):
            # Per-key SINGLE-FLIGHT: concurrent misses share one database
            # read (no distributed lock on the read path).
            loaded = []
            def _load():
                loaded.append(True)
                self._log(message_log, correlation_id, 'INFO', 'query_cache_miss')
                return self._execute_db_read(query_params, config, **kwargs)
            db_data = cache_store.get_or_load(
                cache_key, _load, None, config, deadline=deadline)   # TTL: the cache store's default_ttl_seconds
            if not loaded:
                self._log(message_log, correlation_id, 'INFO', 'query_cache_hit', latency=round(time.time() - start, 3))
                return self.output_dto_model(**db_data).dict()
        else:
            cached_data = self._read_from_cache(cache_key, io_config)
            if cached_data:
                self._log(message_log, correlation_id, 'INFO', 'query_cache_hit', latency=round(time.time() - start, 3))
                return self.output_dto_model(**cached_data).dict()

            self._log(message_log, correlation_id, 'INFO', 'query_cache_miss')
            db_data = self._execute_db_read(query_params, config, **kwargs)
            if db_data:
                self._write_to_cache(cache_key, db_data, io_config)

        latency = time.time() - start
        max_latency = resolve_config('max_latency', config, kwargs, scope='CQRS')
        self._log(message_log, correlation_id, 'INFO', 'query_fetch_complete', latency=round(latency, 3))
        if latency > max_latency:
            raise NFRViolationError(f'Query latency SLO breached: {latency:.2f}s > {max_latency}s')
        return self.output_dto_model(**db_data).dict()

    @abstractmethod
    def _generate_cache_key(self, query_params: dict, tenant_id: str) -> str: pass
    @abstractmethod
    def _read_from_cache(self, cache_key: str, io_config: dict) -> Optional[dict]: pass
    @abstractmethod
    def _execute_db_read(self, query_params: dict, config: dict, **kwargs) -> dict: pass
    @abstractmethod
    def _write_to_cache(self, cache_key: str, data: dict, io_config: dict) -> None: pass
