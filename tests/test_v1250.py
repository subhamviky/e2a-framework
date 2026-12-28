"""v1.25.0: streams, prices, spans, retrieval filters, document changes and critical evaluation cases."""
import asyncio
import contextvars
import json
import logging
import time

import pytest

from e2a import (BaseAgent, BaseLLMAgentService, BaseObservability, BaseToolService, DehydrationInterrupt,
                 ModelResult, Usage)
from e2a.conformance import check_sources

ASK = [{'role': 'user', 'content': 'What is due?'}]
QUIET = {'enable_semantic_cache': False, 'retry_base_backoff': 0.0, 'model_id': 'm1'}


class Service(BaseLLMAgentService):
    """answer: what a unary call returns. streams: one list per attempt; an exception in it is raised there."""

    def __init__(self, answer=None, streams=(), config=None):
        super().__init__({**QUIET, **(config or {})})
        self.answer, self.streams, self.attempts = answer, list(streams), 0

    async def _dispatch_upstream_call(self, messages, model_id, temperature, max_tokens, tools, stop_sequences,
                                      cache_handle, config, **kwargs):
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    async def _dispatch_upstream_stream(self, messages, model_id, temperature, max_tokens, config, **kwargs):
        pieces = self.streams[min(self.attempts, len(self.streams) - 1)]
        self.attempts += 1
        for piece in pieces:
            if isinstance(piece, Exception):
                raise piece
            if isinstance(piece, float):
                await asyncio.sleep(piece)
                continue
            yield piece


def infer(service, config=None, **kwargs):
    return asyncio.run(service.process_inference(ASK, config, tenant_id='t1', **kwargs))


# ------------------------------------------------------------------ usage and prices (EMP-025)
PRICES = {'input_per_mtok': 4.0, 'output_per_mtok': 20.0, 'cache_read_per_mtok': 0.4, 'cache_write_per_mtok': 5.0}


@pytest.mark.parametrize('prices, cost', [
    (PRICES, 1000 * 4 + 500 * 20 + 300 * 0.4 + 200 * 5),
    ({k: v for k, v in PRICES.items() if not k.startswith('cache')}, 1000 * 4 + 500 * 20 + 500 * 4),
    ({**PRICES, 'cache_read_per_mtok': 0}, 1000 * 4 + 500 * 20 + 200 * 5)])
def test_emp_025_each_kind_of_token_has_its_price(prices, cost):
    answer = ModelResult(text='ok', usage=Usage(1000, 500, cache_read_tokens=300, cache_write_tokens=200))
    out = infer(Service(answer), {'model_price_table': {'m1': prices}})
    assert out['cost_usd'] == pytest.approx(cost / 1e6) and out['tokens_used'] == 2000


def test_emp_025_a_usage_without_a_total_is_added_up():
    usage = {'input_tokens': 10, 'output_tokens': 5, 'cache_read_tokens': 3, 'cache_write_tokens': 2}
    assert infer(Service({'text': 'ok', 'usage': usage}))['tokens_used'] == 20


class Telemetry(BaseObservability):
    def __init__(self): self.emitted = []
    def _ship_logs(self, enriched_logs, config, **kwargs): pass
    def _emit_metrics(self, metrics, config, **kwargs): pass
    def _export_traces(self, correlation_id, logs, config, **kwargs): pass

    def _emit_histogram(self, name, value, dimensions=None, config=None, **kwargs):
        self.emitted.append((name, dimensions['direction'], value))


def test_emp_025_cached_tokens_reach_the_telemetry():
    engine = Telemetry()
    infer(Service(ModelResult(text='ok', usage=Usage(10, 5, 3, 2))), {'observability_engine': engine})
    assert engine.emitted == [('e2a.llm.tokens', d, v) for d, v in
                              (('input', 10.0), ('output', 5.0), ('cache_read', 3.0), ('cache_write', 2.0))]


# ------------------------------------------------------------------ spans (core half of EMP-050)
class Tracer(Telemetry):
    """Keeps finished spans; the parent is the span that is current in the context."""
    current = contextvars.ContextVar('test_span', default=None)

    def __init__(self):
        super().__init__()
        self.spans = []

    def span(self, kind, name, attributes=None):
        return Span(self, kind, name, attributes)

    def tree(self):
        return [(s.kind, s.parent and s.parent.kind, s.errors) for s in sorted(self.spans, key=lambda s: s.start)]


class Span:
    def __init__(self, tracer, kind, name, attributes):
        self.tracer, self.kind, self.name, self.attributes, self.errors = tracer, kind, name, dict(attributes), []
        self.left_with = 'open'

    def __enter__(self):
        self.parent, self.start = self.tracer.current.get(), time.perf_counter()
        self.token = self.tracer.current.set(self)
        self.tracer.spans.append(self)
        return self

    def set_attributes(self, attributes): self.attributes.update(attributes)
    def record_error(self, error_type, message=None): self.errors.append((error_type, message))

    def __exit__(self, kind, error, traceback):
        self.left_with, self.end = error, time.perf_counter()
        self.tracer.current.reset(self.token)               # raises in another context
        return True                                         # an engine must not swallow an error


class Lookup(BaseToolService):
    def __init__(self, result): self.result = result
    def _get_endpoint(self, config=None, tenant_id=None, **kwargs): return 'x'
    def _build_payload(self, payload, config=None, **kwargs): return payload
    def _validate_input(self, payload, config=None, **kwargs): return True

    async def _send_request(self, endpoint, body, **kwargs):
        if isinstance(self.result, Exception):
            raise self.result
        return dict(self.result)


class Clerk(BaseAgent):
    agent_name = 'clerk'

    def _prepare(self, state, ctx, io_read, messages):
        state['found'] = io_read.call('orders', {'id': 1})

    def _build_messages(self, state, ctx): return ASK
    def _evaluate_output(self, response, state, ctx, messages): return 1.0
    def _fallback(self, state, ctx, messages): return {}


def clerk(engine, tool=RuntimeError('no route'), answer=ModelResult(text='ok', usage=Usage(10, 5))):
    return Clerk().run({}, {'observability_engine': engine, 'llm_service': Service(answer), 'retries': 0,
                            'tools': {'orders': Lookup(tool)}}, tenant_id='t1', correlation_id='c1')


def test_emp_050_a_run_with_a_model_call_and_a_failed_tool_is_a_tree_of_three_spans():
    engine = Tracer()
    state = clerk(engine)
    assert state['response']['text'] == 'ok'
    assert engine.tree() == [('run', None, []), ('tool', 'run', [('RuntimeError', 'no route')]), ('model', 'run', [])]
    run, tool, model = sorted(engine.spans, key=lambda s: s.start)
    assert run.name == 'invoke_agent clerk' and run.start < tool.start < tool.end < model.start < model.end < run.end
    assert tool.attributes['gen_ai.tool.name'] == 'orders' and tool.attributes['e2a.tool.access'] == 'read'
    assert model.attributes['gen_ai.request.model'] == 'm1' and model.attributes['gen_ai.usage.output_tokens'] == 5
    assert all(s.attributes['e2a.tenant_id'] == 't1' and s.attributes['e2a.correlation_id'] == 'c1' for s in engine.spans)
    assert run.attributes['e2a.status'] == 'SUCCESS' and 'args' not in tool.attributes


def test_emp_050_a_failed_model_call_marks_the_model_and_the_run():
    engine = Tracer()
    clerk(engine, {'physical_success': True}, ValueError('bad request'))
    run, tool, model = sorted(engine.spans, key=lambda s: s.start)
    assert tool.errors == [] and model.errors == [('ValueError', 'bad request')] and run.errors[0][0] == 'RuntimeError'
    assert run.attributes['e2a.status'] == 'FAILED' and {s.left_with for s in engine.spans} == {None}


@pytest.mark.parametrize('result, error', [({'physical_success': False, 'status': 503, 'error': 'down'}, ('503', 'down')),
                                           ({'physical_success': True, 'status': 200}, None)])
def test_emp_050_a_tool_that_reports_a_failure_is_an_error(result, error):
    engine = Tracer()
    clerk(engine, result)
    assert [s.errors for s in engine.spans if s.kind == 'tool'] == [[error] if error else []]


class NoSpan(Telemetry):
    span = None


class RaisingSpan(Telemetry):
    def span(self, kind, name, attributes=None): raise RuntimeError('tracing is down')


class RaisingHandle(Tracer):
    def span(self, kind, name, attributes=None):
        class Broken(Span):
            def set_attributes(self, attributes): raise RuntimeError('down')
            def record_error(self, error_type, message=None): raise RuntimeError('down')

            def __exit__(self, *error):
                super().__exit__(*error)
                raise RuntimeError('down')
        return Broken(self, kind, name, attributes)


@pytest.mark.parametrize('engine', [None, object(), Telemetry(), NoSpan(), RaisingSpan(), RaisingHandle()])
def test_emp_050_tracing_never_breaks_a_request(engine):
    assert clerk(engine)['response']['text'] == 'ok'


def test_emp_050_a_pause_for_an_approval_is_no_error():
    class Asks(Clerk):
        def _prepare(self, state, ctx, io_read, messages): raise DehydrationInterrupt({'approval': 'needed'})
    engine = Tracer()
    with pytest.raises(DehydrationInterrupt):
        Asks().run({}, {'observability_engine': engine}, tenant_id='t1')
    assert engine.spans[0].errors == [] and engine.spans[0].attributes['e2a.status'] == 'PAUSED'


def test_an_adapter_may_implement_an_optional_port_method():
    source = ('from e2a import BaseObservability\nclass Otel(BaseObservability):\n'
              '    def span(self, kind, name, attributes=None): ...\n    def record_telemetry(self): ...\n')
    assert [(f.rule, f.where) for f in check_sources({'x.py': source})] == [('R1', 'Otel.record_telemetry')]
