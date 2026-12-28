"""E2A: BaseObservability.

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
from typing import Any, AsyncGenerator, Callable, ContextManager, Dict, List, Optional

from ._contract import optional_port
from .core import DehydrationInterrupt

 
# ==================================================
# BaseObservability & BaseGovernanceFramework — Foundation classes
# referenced by BaseAgent.run() / BaseWorkflow.execute() below.
# Defined ahead of BaseValidationService since both are wired in via
# config['observability_engine'] / config['governance_engine'] before
# any agent-specific class is reached.
# ==================================================
 

def _framework_version() -> str:
    """v1.5.1: the installed E2A version (it said 'e2a-v1.0' for every release)."""
    from . import __version__
    return f'e2a-v{__version__}'


class SpanHandle:
    """What span() yields (v1.25.0). This one does nothing; an engine that traces returns its own."""

    @optional_port
    def set_attributes(self, attributes: Dict[str, Any]) -> None:
        """Add facts that are known only later, such as the token counts of a model call."""

    @optional_port
    def record_error(self, error_type: str, message: Optional[str] = None) -> None:
        """The work failed. The message is raw text of a system or a model: mask it before it is exported."""


class open_span(SpanHandle):
    """A span around a piece of framework work (v1.25.0): engine.span(), without any way for the engine
    to break the request. An engine without span(), one that raises, and None are all the same: no span.

    The engine's context manager is always left without an exception: an error reaches it only through
    record_error(), at most once, so there is one place where its text is masked. A pause for an
    approval (DehydrationInterrupt) is e2a.status PAUSED, not an error."""

    def __init__(self, engine: Any, kind: str, name: str, attributes: Dict[str, Any] = None) -> None:
        self._engine, self._kind, self._name = engine, kind, name
        self._attributes = {k: v for k, v in (attributes or {}).items() if v is not None}
        self._manager, self._handle, self._failed = None, None, False

    def _guarded(self, call: Callable[[], Any]) -> Any:
        try:
            return call()
        except Exception as e:
            logging.error(f'span {self._name!r}: {type(e).__name__} in the observability engine')

    def __enter__(self) -> 'open_span':
        def start():
            manager = self._engine.span(self._kind, self._name, self._attributes)
            self._handle = manager.__enter__()
            self._manager = manager
        if callable(getattr(self._engine, 'span', None)):
            self._guarded(start)
        return self

    def set_attributes(self, attributes: Dict[str, Any]) -> None:
        """Pass the facts to the engine, without those that are None."""
        if self._manager is not None:
            self._guarded(lambda: self._handle.set_attributes({k: v for k, v in attributes.items() if v is not None}))

    def record_error(self, error_type: str, message: Optional[str] = None) -> None:
        """Pass the first error to the engine; later ones are dropped."""
        if self._manager is not None and not self._failed:
            self._failed = True
            self._guarded(lambda: self._handle.record_error(error_type, message))

    def __exit__(self, kind, error, traceback) -> bool:
        if isinstance(error, DehydrationInterrupt):
            self.set_attributes({'e2a.status': 'PAUSED'})
        elif error is not None and not isinstance(error, GeneratorExit):      # a stream that its reader closed
            self.record_error(type(error).__name__, str(error))
        if self._manager is not None:
            self._guarded(lambda: self._manager.__exit__(None, None, None))
        return False


class BaseObservability(ABC):
    """Template method abstract class for Enterprise Telemetry.
    record_telemetry() is the single public entry point (Section 2.10).
    A subclass that omits any @abstractmethod hook below fails at
    instantiation rather than shipping a no-op integration to production."""
 
    def record_telemetry(self, message_log: List[dict], correlation_id: str,
                          config: Dict[str, Any] = None, **kwargs) -> None:
        """Public entry point, called at the end of a request: add tenant, correlation id, time and version to
        every log entry, count tokens and errors, and pass both to the three hooks. When a hook fails, the
        entries go to the local log and nothing is raised."""
        config = config or {}
        enriched_logs = []
        for entry in (message_log or []):
            enriched_logs.append({
                **entry,
                'correlation_id': correlation_id,
                'tenant_id': kwargs.get('tenant_id', 'UNKNOWN_TENANT'),
                'host_epoch_ms': int(time.time() * 1000),
                'framework_version': _framework_version(),
            })
        metrics = self.__extract_metrics(enriched_logs)
        try:
            self._ship_logs(enriched_logs, config, **kwargs)
            if metrics:
                self._emit_metrics(metrics, config, **kwargs)
            self._export_traces(correlation_id, enriched_logs, config, **kwargs)
        except Exception as e:
            logging.error(f'Telemetry dispatch failed for {correlation_id}: {e}')
            for log in enriched_logs:
                logging.info(log)
 
    def record_inference(self, attributes: Dict[str, Any], config: Dict[str, Any] = None, **kwargs) -> None:
        """Public (v1.6.1, P12): one model call, as BaseLLMAgentService describes it (tenant,
        agent, step, status, model, tokens, cost_usd, fallback, refusal). Emits
        e2a.llm.inference_total, e2a.llm.tokens (direction input, output, cache_read or
        cache_write) and e2a.llm.cost_usd through the metric hooks;
        never raises into the request path."""
        try:
            dims = {k: attributes.get(a) for k, a in (('tenant_id', 'e2a.tenant_id'), ('agent', 'e2a.agent'),
                                                      ('status', 'e2a.status'), ('model', 'gen_ai.request.model'))
                    if attributes.get(a) is not None}
            self._emit_counter('e2a.llm.inference_total', 1, dims, config, **kwargs)
            for direction in ('input', 'output'):
                tokens = attributes.get(f'gen_ai.usage.{direction}_tokens')
                if tokens is not None:
                    self._emit_histogram('e2a.llm.tokens', float(tokens), {**dims, 'direction': direction}, config, **kwargs)
            for direction in ('cache_read', 'cache_write'):          # v1.25.0: only when the call used a cache
                tokens = attributes.get(f'e2a.usage.{direction}_tokens')
                if tokens:
                    self._emit_histogram('e2a.llm.tokens', float(tokens), {**dims, 'direction': direction}, config, **kwargs)
            if attributes.get('e2a.cost_usd') is not None:
                self._emit_counter('e2a.llm.cost_usd', float(attributes['e2a.cost_usd']), dims, config, **kwargs)
        except Exception as e:
            logging.error(f'record_inference failed: {e}')

    @optional_port
    def span(self, kind: str, name: str, attributes: Dict[str, Any] = None) -> ContextManager[SpanHandle]:
        """Public (v1.25.0): a context manager around one piece of work, which yields a SpanHandle.
        Core opens one for each BaseAgent.run (kind 'run'), each model call including streams
        ('model') and each tool call through io_read or io_modify ('tool'). They nest through the
        current context (contextvars), also across await and the bridge from synchronous agents.
        Default: does nothing. An engine that traces overrides it, starts a real span here, makes it
        current, ends it on exit, and masks all text. Attribute names follow the OpenTelemetry GenAI
        conventions where they exist, else e2a.*. A model span of a stream is current for the
        adapter's code, not for the code that reads the stream."""
        return contextlib.nullcontext(SpanHandle())

    def __extract_metrics(self, enriched_logs: List[dict]) -> Dict[str, float]:
        # Base-owned, never overridden. Single pass: counts ERROR-level
        # entries into error_count and tokens into total_tokens.
        # v1.24.0 (E2A-075): a model call is logged by the model service (llm_tokens_used), and
        # once more in the total of the BaseAgent that made it (tokens_used of agent_run_complete).
        # The larger of the two sums counts each call once: calls outside a BaseAgent have only the
        # first entry, and an agent that runs its model elsewhere has only the second.
        errors, by_service, by_agent, other = 0, 0.0, 0.0, 0.0
        for log in enriched_logs:
            if log.get('level') == 'ERROR':
                errors += 1
            by_service += log.get('llm_tokens_used') or 0
            if log.get('event') == 'agent_run_complete':
                by_agent += log.get('tokens_used') or 0
            else:
                other += log.get('tokens_used') or 0
        return {'total_tokens': other + max(by_service, by_agent), 'error_count': errors}
 
    @abstractmethod
    def _ship_logs(self, enriched_logs: List[dict], config: Dict[str, Any], **kwargs) -> None:
        """kwargs: log_sink. Ship enriched log entries to the configured
        sink (CloudWatch Logs / Datadog / Cloud Logging)."""
 
    @abstractmethod
    def _emit_metrics(self, metrics: Dict[str, float], config: Dict[str, Any], **kwargs) -> None:
        """kwargs: namespace, dimensions. Emit the aggregate metrics
        record_telemetry() derived (total_tokens, error_count)."""
 
    @abstractmethod
    def _export_traces(self, correlation_id: str, logs: List[dict],
                        config: Dict[str, Any], **kwargs) -> None:
        """kwargs: trace_id, service_name. If trace_context (Section 2.1)
        is present, this is where it is forwarded as the W3C traceparent
        header to the next hop — correlation_id remains the internal
        join key; trace_context is what crosses the wire."""
 
    # Optional typed emitters — a subclass overrides these instead of, or
    # alongside, _emit_metrics() if the metrics backend distinguishes
    # metric types (OTel Counter/Histogram/Gauge). Default no-op: a
    # subclass that only implements _emit_metrics() above still works.
    def _emit_counter(self, name: str, value: float, dimensions: Dict[str, Any] = None,
                       config: Dict[str, Any] = None, **kwargs) -> None:
        pass
 
    def _emit_histogram(self, name: str, value: float, dimensions: Dict[str, Any] = None,
                         config: Dict[str, Any] = None, **kwargs) -> None:
        pass
 
    def _emit_gauge(self, name: str, value: float, dimensions: Dict[str, Any] = None,
                     config: Dict[str, Any] = None, **kwargs) -> None:
        pass
