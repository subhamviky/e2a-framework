"""v1.25.0: streams, prices, spans, retrieval filters, document changes and critical evaluation cases."""
import asyncio
import contextvars
import json
import logging
import time

import pytest

from e2a import (BaseAgent, BaseEmbeddingModel, BaseIndexingPipeline, BaseLLMAgentService, BaseObservability,
                 BaseRAGPipeline, BaseReranker, BaseToolService, BaseVectorIndex, CircuitOpenError, DeadlineExceeded,
                 DehydrationInterrupt, FilterNotSupported, ModelRefusal, ModelResult, RAGPipeline, SearchFilter, Usage)
from e2a.conformance import check_sources
from e2a.evals import EvalOutcome
from e2a.port_contract import check_vector_index
from e2a.release import ProjectReleaseGate, gate_report
from e2a_inmemory_adapters import InMemoryVectorIndex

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

    def _prepare(self, state, ctx, io_read, agent_log):
        state['found'] = io_read.call('orders', {'id': 1})

    def _build_messages(self, state, ctx): return ASK
    def _evaluate_output(self, response, state, ctx, agent_log): return 1.0
    def _fallback(self, state, ctx, agent_log): return {}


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
        def _prepare(self, state, ctx, io_read, agent_log): raise DehydrationInterrupt({'approval': 'needed'})
    engine = Tracer()
    with pytest.raises(DehydrationInterrupt):
        Asks().run({}, {'observability_engine': engine}, tenant_id='t1')
    assert engine.spans[0].errors == [] and engine.spans[0].attributes['e2a.status'] == 'PAUSED'


def test_an_adapter_may_implement_an_optional_port_method():
    source = ('from e2a import BaseObservability\nclass Otel(BaseObservability):\n'
              '    def span(self, kind, name, attributes=None): ...\n    def record_telemetry(self): ...\n')
    assert [(f.rule, f.where) for f in check_sources({'x.py': source})] == [('R1', 'Otel.record_telemetry')]


# ------------------------------------------------------------------ streams (E2A-063)
CUT = ConnectionError('connection reset')
CLOSING = {'text': '', 'stop_reason': 'tool_use', 'tool_calls': [{'id': 'c1', 'name': 'find', 'arguments': {'q': 1}}],
           'usage': {'input_tokens': 100, 'output_tokens': 20, 'cache_read_tokens': 0, 'cache_write_tokens': 0}}


def stream(service, config=None, seen=None, **kwargs):
    seen = [] if seen is None else seen

    async def read():
        async for piece in service.process_inference_stream(ASK, config, tenant_id='t1', **kwargs):
            seen.append(piece)
        return seen
    return asyncio.run(read())


@pytest.mark.parametrize('first', [[CUT], ['Your cre', CUT]])            # the second: received, but still held back
def test_e2a_063_an_error_before_the_first_shown_piece_is_retried(first):
    service, failed = Service(streams=[first, ['Hello ', 'you']]), []
    assert ''.join(stream(service, failed_keys=failed)) == 'Hello you'
    assert service.attempts == 2 and failed == []


def test_e2a_063_after_a_shown_piece_nothing_is_retried():
    service, seen, failed = Service(streams=[['Hello', CUT], ['again']]), [], []
    with pytest.raises(ConnectionError):
        stream(service, {'dlp_enabled': False}, seen, correlation_id='c1', failed_keys=failed)
    assert seen == ['Hello'] and service.attempts == 1 and failed == ['c1']


@pytest.mark.parametrize('error, retries, attempts', [(CUT, 1, 2), (CUT, 0, 1), (ValueError('bad request'), 2, 1)])
def test_e2a_063_a_stream_follows_the_retry_rules_of_a_normal_call(error, retries, attempts):
    service = Service(streams=[[error]])
    with pytest.raises(type(error)):
        stream(service, {'llm_max_retries': retries})
    assert service.attempts == attempts


def test_e2a_063_the_option_ends_a_stream_with_its_result():
    service = Service(streams=[['Let me ', 'look.', CLOSING]])
    prices = {'model_price_table': {'m1': {'input_per_mtok': 1.0, 'output_per_mtok': 2.0}}}
    *text, result = stream(service, prices, include_result=True, correlation_id='c1')
    assert ''.join(text) == 'Let me look.' == result['text'] and result['status'] == 'SUCCESS'
    assert result['tool_calls'] == CLOSING['tool_calls'] and result['action'] == 'TOOL_CALL_DETECTED'
    assert result['stop_reason'] == 'tool_use' and result['usage'] == CLOSING['usage'] and result['tokens_used'] == 120
    assert result['cost_usd'] == pytest.approx(140 / 1e6) and result['correlation_id'] == 'c1'


@pytest.mark.parametrize('closing', [CLOSING, ModelResult(text='', stop_reason='max_tokens', usage=Usage(1, 1))])
def test_e2a_063_without_the_option_a_caller_still_gets_only_text(closing):
    assert ''.join(stream(Service(streams=[['a ', 'b', closing]]))) == 'a b'


def test_e2a_063_an_adapter_without_a_closing_result_still_gives_one():
    *text, result = stream(Service(streams=[['a ', 'b']]), include_result=True)
    assert text == ['a b'] and result['text'] == 'a b' and result['physical_success'] and 'stop_reason' not in result


def test_e2a_063_a_cut_answer_is_marked():
    closing = ModelResult(stop_reason='max_tokens', usage=Usage(1, 1))
    assert stream(Service(streams=[['a', closing]]), include_result=True)[-1]['truncated'] is True


@pytest.mark.parametrize('end', [{'text': '', 'stop_reason': 'refusal', 'metadata': {'refusal_category': 'policy'}},
                                 ModelRefusal('p', 'm1', '', 'policy')])
def test_e2a_063_a_refusal_is_reported_as_in_a_normal_call(end):
    failed = []
    result = stream(Service(streams=[['a', end]]), include_result=True, failed_keys=failed)[-1]
    assert result['status'] == 'REFUSED' and result['refusal']['category'] == 'policy' and failed == []


def test_e2a_063_the_result_is_masked_like_the_text():
    *text, result = stream(Service(streams=[['card 4111 1111 ', '1111 1111 ok', CLOSING]]), include_result=True)
    assert '4111' not in ''.join(text) + result['text'] and result['dlp_redactions'] == 1


def test_e2a_063_streams_count_for_the_circuit_breaker():
    config = {'circuit_failure_threshold': 2, 'llm_max_retries': 0, 'dlp_enabled': False}
    service = Service(streams=[['shown', CUT], [CUT], ['fine']], config=config)
    for _ in range(2):                                      # a failure in the middle counts too
        with pytest.raises(ConnectionError):
            stream(service)
    with pytest.raises(CircuitOpenError):
        stream(service)
    assert service.attempts == 2


def test_e2a_063_a_stream_that_its_reader_leaves_does_not_block_the_circuit():
    config = {'circuit_failure_threshold': 1, 'circuit_reset_seconds': 0.0, 'llm_max_retries': 0, 'dlp_enabled': False}
    service = Service(streams=[[CUT], ['a', 'b'], ['fine']], config=config)
    with pytest.raises(ConnectionError):
        stream(service)

    async def leave():
        pieces = service.process_inference_stream(ASK, tenant_id='t1')
        assert await anext(pieces) == 'a'                   # the probe of the half-open circuit
        await pieces.aclose()
    asyncio.run(leave())
    assert stream(service) == ['fine'] and service.inflight == 0


def test_e2a_063_a_running_stream_does_not_block_the_other_calls_after_an_outage():
    config = {'circuit_failure_threshold': 3, 'circuit_reset_seconds': 0.0, 'llm_max_retries': 0, 'dlp_enabled': False}
    service = Service(answer={'text': 'ok'}, streams=[[CUT], [CUT], [CUT], ['a', CUT]], config=config)
    for _ in range(3):
        with pytest.raises(ConnectionError):
            stream(service)

    async def both():
        pieces = service.process_inference_stream(ASK, tenant_id='t1')
        assert await anext(pieces) == 'a'                   # the trial call: the service answers again
        assert service._resilience.breaker.state == 'half_open' and service._resilience.breaker.allow()
        service._resilience.breaker.release()
        with pytest.raises(ConnectionError):                # it fails later: that counts, the circuit stays open
            await anext(pieces)
        assert service._resilience.breaker._failures == 4
        return await service.process_inference(ASK, tenant_id='t1')
    assert asyncio.run(both())['status'] == 'SUCCESS'


@pytest.mark.parametrize('ending', ['throttled', 'cancelled'])
def test_a_normal_trial_call_without_a_verdict_does_not_block_the_circuit(ending):
    class Throttled(Exception):
        status_code = 429

    class Slow(Service):
        async def _dispatch_upstream_call(self, *args, **kwargs):
            if self.answer == 'slow':
                await asyncio.sleep(5)
            return await super()._dispatch_upstream_call(*args, **{**dict.fromkeys(
                ('messages', 'model_id', 'temperature', 'max_tokens', 'tools', 'stop_sequences', 'cache_handle', 'config')),
                **kwargs})
    service = Slow(answer=CUT, config={'circuit_failure_threshold': 1, 'circuit_reset_seconds': 0.0, 'llm_max_retries': 0})
    assert infer(service)['status'] == 'FAILED'
    if ending == 'throttled':
        service.answer = Throttled('slow down')
        assert infer(service)['error_kind'] == 'throttled'
    else:
        service.answer = 'slow'
        with pytest.raises(asyncio.TimeoutError):
            asyncio.run(asyncio.wait_for(service.process_inference(ASK, tenant_id='t1'), 0.02))
    service.answer = {'text': 'ok'}
    assert infer(service)['status'] == 'SUCCESS'


def test_e2a_063_a_cancelled_probe_does_not_block_the_circuit():
    service = Service(answer=CUT, config={'circuit_failure_threshold': 1, 'circuit_reset_seconds': 0.0,
                                          'llm_max_retries': 0})
    assert infer(service)['status'] == 'FAILED'
    service.streams = [[5.0]]

    async def cancel():
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(anext(service.process_inference_stream(ASK, tenant_id='t1')), 0.02)
    asyncio.run(cancel())
    service.answer = {'text': 'ok'}
    assert infer(service)['status'] == 'SUCCESS'


@pytest.mark.parametrize('pieces', [[5.0, 'late'], ['a', 5.0, 'late']])
def test_e2a_063_the_deadline_bounds_the_wait_for_a_piece(pieces):
    service, started = Service(streams=[pieces]), time.monotonic()
    with pytest.raises(DeadlineExceeded):
        stream(service, {'dlp_enabled': False}, deadline=0.05)
    assert time.monotonic() - started < 2 and service.attempts == 1


def test_e2a_063_the_quota_is_settled_once_with_the_reported_tokens():
    service = Service(streams=[[CUT], ['a', CLOSING]], config={'max_tpm': 100000, 'max_output_tokens': 1000})
    settled = []
    original = service._BaseLLMAgentService__settle_quota
    service._BaseLLMAgentService__settle_quota = lambda *a, **k: (settled.append(k['used']), original(*a, **k))
    stream(service)
    assert settled == [120] and service._tpm_tokens == pytest.approx(100000 - 120, abs=5)


def test_emp_050_the_span_of_a_stream_belongs_to_the_adapter_not_to_the_reader():
    engine, inside = Tracer(), []

    class Watching(Service):
        async def _dispatch_upstream_stream(self, *args, **kwargs):
            inside.append(engine.current.get())
            async for piece in super()._dispatch_upstream_stream(*args, **kwargs):
                yield piece

    service = Watching(streams=[['a', 'b', CLOSING]], config={'observability_engine': engine, 'dlp_enabled': False})

    async def read():
        pieces = service.process_inference_stream(ASK, tenant_id='t1')
        await anext(pieces)
        assert engine.current.get() is None
        await asyncio.create_task(pieces.aclose())           # closed from another context
    asyncio.run(read())
    stream(service)
    left, whole = engine.spans
    assert inside == [left, whole] and left.errors == whole.errors == []
    assert whole.attributes['e2a.stream'] is True and whole.attributes['gen_ai.usage.input_tokens'] == 100
    service.streams, service.attempts = [[ValueError('bad')]], 0
    with pytest.raises(ValueError):
        stream(service)
    assert engine.spans[-1].errors == [('ValueError', 'bad')]


# ------------------------------------------------------------------ retrieval
class Model(BaseEmbeddingModel):
    dimensions = 2

    def __init__(self, model_id='emb-1'): self.model_id = model_id
    def embed_query(self, text): return [1.0, 0.0]
    def embed_documents(self, texts): return [[1.0, i / 10] for i, _ in enumerate(texts)]


class Indexing(BaseIndexingPipeline):
    def __init__(self, index, model=None): self.vector_index, self.embedding_model = index, model or Model()

    def _chunk_documents(self, document, config=None, **kwargs):
        fields = {k: v for k, v in document.items() if k not in ('id', 'op', 'text', 'change_number')}
        return [{'text': text, 'metadata': {'chunk_id': f"{document['id']}#{i}", 'doc_id': document['id'], **fields}}
                for i, text in enumerate(document['text'].split('|'))]

    def _handle_error(self, error, document, config=None, **kwargs):
        kwargs['message_log'].append({'error': str(error)})


class Retrieval(BaseRAGPipeline):
    def __init__(self, index, model=None, reranker=None):
        self.vector_index, self.embedding_model, self.reranker = index, model or Model(), reranker

    def _evaluate_answer(self, answer, config=None, **kwargs): return 1.0


class OldIndex(BaseVectorIndex):
    """An index written before v1.25.0."""

    def __init__(self): self.chunks, self.asked = {}, []
    def upsert(self, namespace, chunks, vectors): self.chunks.update({c['metadata']['chunk_id']: c for c in chunks})

    def delete(self, namespace, doc_id):
        self.chunks = {k: c for k, c in self.chunks.items() if c['metadata']['doc_id'] != doc_id}

    def search(self, namespace, query_text, query_vector, top_k):
        self.asked.append(top_k)
        return [dict(c) for c in list(self.chunks.values())[:top_k]]


def ids(hits):
    return [h['metadata']['doc_id'] for h in hits]


DOCS = [{'id': f'd{i}', 'text': 'terms', 'department': 'sales'} for i in range(6)] + [
    {'id': 'h1', 'text': 'terms', 'department': 'hr', 'region': 'eu'},
    {'id': 'h2', 'text': 'terms', 'department': 'hr', 'region': 'us'}]


def test_the_reference_index_passes_the_whole_contract():
    passed = ' '.join(check_vector_index(InMemoryVectorIndex))
    assert 'beyond top_k' in passed and 'concurrent changes' in passed and 'first description stays' in passed


def test_an_index_that_filters_after_the_search_fails_the_contract():
    class After(InMemoryVectorIndex):
        def search(self, namespace, query_text, query_vector, top_k, filter=None):
            hits = super().search(namespace, query_text, query_vector, top_k)
            return [h for h in hits if filter is None or filter.matches(h)]
    with pytest.raises(AssertionError, match='part of the search'):
        check_vector_index(After)


# ---- the filter (E2A-065)
@pytest.mark.parametrize('wanted, found', [
    ({'department': 'hr'}, ['h1', 'h2']), ({'department': 'legal'}, []), ({'department': 'hr', 'region': 'eu'}, ['h1']),
    ({'region': ['eu', 'us']}, ['h1', 'h2']), (SearchFilter(one_of={'region': {'us'}}), ['h2'])])
def test_e2a_065_a_filter_limits_the_search_itself(wanted, found):
    index = InMemoryVectorIndex()
    Indexing(index).ingest(DOCS, tenant_id='t1')
    Indexing(index).ingest([{'id': 'x', 'text': 'terms', 'department': 'hr', 'region': 'eu'}], tenant_id='t2')
    assert ids(Retrieval(index).retrieve('terms', tenant_id='t1', filter=wanted, top_k=2)) == found


def test_e2a_065_an_index_without_filter_support_refuses_and_searches_nothing():
    index = OldIndex()
    with pytest.raises(FilterNotSupported, match='OldIndex'):
        Retrieval(index).retrieve('terms', tenant_id='t1', filter={'department': 'hr'})
    assert index.asked == [] and Retrieval(index).retrieve('terms', tenant_id='t1') == []


class OwnSearch(Retrieval):
    supports_filter = True

    def _search_index(self, query_text, query_vector, config=None, tenant_id=None, **kwargs):
        return [{'filter': kwargs.get('filter')}]


def test_e2a_065_a_pipeline_that_searches_itself_has_to_declare_the_filter():
    class Silent(Retrieval):
        def _search_index(self, query_text, query_vector, config=None, tenant_id=None, **kwargs): return ['all']

    class Replaced(OwnSearch):                                # the promise of the parent is not its own
        def _search_index(self, query_text, query_vector, config=None, tenant_id=None, **kwargs): return ['all']

    for pipeline in (Silent, Replaced):
        with pytest.raises(FilterNotSupported, match=pipeline.__name__):
            pipeline(InMemoryVectorIndex()).retrieve('terms', tenant_id='t1', filter={'a': 1})
        assert pipeline(InMemoryVectorIndex()).retrieve('terms', tenant_id='t1') == ['all']
    hit, = OwnSearch(None).retrieve('terms', tenant_id='t1', filter={'a': 1})
    assert hit['filter'] == SearchFilter(equals={'a': 1})


def test_e2a_065_a_pipeline_that_passes_the_filter_on_needs_an_index_that_filters():
    class Swallows(OldIndex):
        def search(self, namespace, query_text, query_vector, top_k, **kwargs): return ['all']

    class Logs(Retrieval):
        supports_filter = True

        def _search_index(self, *args, **kwargs): return super()._search_index(*args, **kwargs)
    with pytest.raises(FilterNotSupported, match='Swallows'):
        Logs(Swallows()).retrieve('terms', tenant_id='t1', filter={'department': 'hr'})
    index = InMemoryVectorIndex()
    Indexing(index).ingest(DOCS, tenant_id='t1')
    assert ids(Logs(index).retrieve('terms', tenant_id='t1', filter={'department': 'hr'})) == ['h1', 'h2']


@pytest.mark.parametrize('wanted', [{}, {'department': None}, {'department': []}, {'a b': 1}, {"x' or 1": 1}, {'a': {'b': 1}},
                                    'department', {'a': float('nan')}])
def test_e2a_065_an_unclear_filter_is_refused(wanted):
    with pytest.raises(ValueError, match='filter'):
        Retrieval(InMemoryVectorIndex()).retrieve('terms', tenant_id='t1', filter=wanted)


def test_e2a_065_values_match_only_their_own_type():
    level = lambda value: SearchFilter(equals={'level': value}).matches
    assert level(1)({'level': 1.0}) and level('1')({'metadata': {'level': '1'}}) and level(True)({'level': True})
    assert not (level(1)({'level': '1'}) or level(1)({'level': True}) or level('1')({'level': ['1']}) or level('1')({}))


def test_e2a_065_an_unknown_argument_is_an_error():
    class Language(Retrieval):
        retrieve_options = frozenset({'dialect'})

        def _search_index(self, query_text, query_vector, config=None, tenant_id=None, language=None, **kwargs):
            return [language, kwargs.get('dialect')]
    for name in ('filters', 'department', 'topk'):
        with pytest.raises(TypeError, match=name):
            Retrieval(OldIndex()).retrieve('terms', tenant_id='t1', **{name: 'x'})
    Retrieval(OldIndex()).retrieve('terms', tenant_id='t1', top_k=2, rerank_top_n=1, hybrid_alpha=0.2)
    assert Language(None).retrieve('terms', tenant_id='t1', language='de', dialect='ch') == ['de', 'ch']


# ---- late events (E2A-064)
def feed(index, *events, tenant='t1'):
    log = []
    return [Indexing(index).ingest([{'id': 'C-88', **event}], tenant_id=tenant, message_log=log) for event in events], log


def test_e2a_064_a_late_event_does_not_replace_a_newer_version():
    index = InMemoryVectorIndex()
    (new, late), log = feed(index, {'text': 'terms v2', 'change_number': 2}, {'text': 'terms v1', 'change_number': 1})
    assert [h['text'] for h in Retrieval(index).retrieve('terms', tenant_id='t1')] == ['terms v2']
    assert (new['indexed'], new['ignored_keys']) == (1, [])
    assert (late['indexed'], late['ignored_keys'], late['failed_keys']) == (0, ['C-88'], [])
    assert log[-1]['event'] == 'indexing_stale_events_ignored' and log[-1]['doc_ids'] == ['C-88']


def test_e2a_064_a_late_upsert_does_not_bring_a_deleted_document_back():
    index = InMemoryVectorIndex()
    (_, deleted, late), _ = feed(index, {'text': 'v1', 'change_number': 1}, {'op': 'delete', 'change_number': 3},
                                 {'text': 'v2', 'change_number': 2})
    assert deleted['deleted'] == 1 and late['ignored_keys'] == ['C-88']
    assert Retrieval(index).retrieve('terms', tenant_id='t1') == []
    feed(index, {'text': 'v2', 'change_number': 2}, tenant='t2')           # another tenant has its own numbers
    assert len(Retrieval(index).retrieve('terms', tenant_id='t2')) == 1


def test_e2a_064_a_new_version_leaves_no_old_passage():
    index = InMemoryVectorIndex()
    feed(index, {'text': 'one|two|three', 'change_number': 1}, {'text': 'four', 'change_number': 2})
    assert [h['text'] for h in Retrieval(index).retrieve('terms', tenant_id='t1')] == ['four']


@pytest.mark.parametrize('number', ['2', 2.0, True, -1])
def test_e2a_064_a_number_that_cannot_be_compared_fails_the_document(number):
    index = InMemoryVectorIndex()
    (result,), _ = feed(index, {'text': 'v', 'change_number': number})
    assert result['failed_keys'] == ['C-88'] and index.is_empty()


def test_e2a_064_a_number_that_nobody_would_compare_fails_the_document():
    class Own(Indexing):
        def _write_index(self, chunks, vectors, config=None, tenant_id=None, **kwargs): raise AssertionError('not used')
    index = OldIndex()
    (result, old), log = feed(index, {'text': 'v', 'change_number': 1}, {'text': 'v'})
    assert result['failed_keys'] == ['C-88'] and 'supports_change_numbers' in log[0]['error']
    assert old['indexed'] == 1 and list(index.chunks) == ['C-88#0']         # without a number: as before
    own = Own(InMemoryVectorIndex()).ingest([{'id': 'd', 'text': 'v', 'change_number': 1}], tenant_id='t1')
    assert own['failed_keys'] == ['d']


# ---- which model filled the index (core half of EMP-039)
def both(index, model='emb-1'):
    return RAGPipeline(Indexing(index, Model(model)), Retrieval(index, Model(model)))


def test_emp_039_another_model_on_a_filled_index_is_refused(caplog):
    index = InMemoryVectorIndex()
    assert both(index).retrieve('terms', tenant_id='t1') == []               # an empty index says nothing yet
    both(index).ingest(DOCS, tenant_id='t1')
    assert index.read_description() == {'embedding_model': 'emb-1', 'dimensions': 2}
    both(index).retrieve('terms', tenant_id='t1')
    for start in (lambda: both(index, 'emb-2'), lambda: Retrieval(index, Model('emb-2')).retrieve('x', tenant_id='t1'),
                  lambda: Indexing(index, Model('emb-2')).ingest(DOCS, tenant_id='t1')):
        with pytest.raises(ValueError, match="embedding_model 'emb-1', not 'emb-2'"):
            start()
    assert caplog.records == []


def test_emp_039_a_model_that_cannot_embed_does_not_claim_the_empty_index():
    class Misspelled(Model):
        def embed_documents(self, texts): raise RuntimeError('no such model')
    index = InMemoryVectorIndex()
    assert len(Indexing(index, Misspelled('emb-l')).ingest(DOCS, tenant_id='t1')['failed_keys']) == len(DOCS)
    assert index.is_empty() and index.read_description() is None
    assert both(index).ingest(DOCS, tenant_id='t1')['indexed'] == len(DOCS)
    assert index.read_description()['embedding_model'] == 'emb-1'


def test_emp_039_a_filled_index_without_a_description_gives_one_warning(caplog):
    index = InMemoryVectorIndex()
    index.upsert('rag_t1', [{'id': 'a', 'text': 'terms'}], [[1.0, 0.0]])
    pipeline = Retrieval(index)
    with caplog.at_level(logging.WARNING):
        assert len(pipeline.retrieve('terms', tenant_id='t1')) == 1 == len(pipeline.retrieve('terms', tenant_id='t1'))
    assert len(caplog.records) == 1 and 'embedding model' in caplog.text and index.read_description() is None


def test_emp_039_a_description_for_each_namespace():
    class PerTenant(InMemoryVectorIndex):
        description_scope = 'namespace'

        def __init__(self):
            super().__init__()
            self.kept = {'rag_t1': {'embedding_model': 'emb-1'}, 'rag_t2': {'embedding_model': 'emb-2'}}

        def read_description(self, namespace=None): return self.kept.get(namespace)
    pipeline = both(PerTenant())
    assert pipeline.retrieve('terms', tenant_id='t1') == []
    with pytest.raises(ValueError, match='rag_t2'):
        pipeline.retrieve('terms', tenant_id='t2')


# ---- candidates for the reranker (core half of EMP-043) and the fields of a citation
class Backwards(BaseReranker):
    def rerank(self, query, hits, top_n, config=None):
        self.got = len(hits)
        return list(reversed(hits))[:top_n]


@pytest.mark.parametrize('config, kwargs, searched, returned', [
    ({}, {}, 20, 5), ({'rag_candidates': 8}, {}, 8, 5), ({}, {'rerank_top_n': 3}, 20, 3), ({}, {'top_k': 2}, 20, 2),
    ({'rag_candidates': 8}, {'top_k': 30}, 30, 30)])
def test_emp_043_a_reranker_chooses_from_more_candidates(config, kwargs, searched, returned):
    index, reranker = OldIndex(), Backwards()
    index.chunks = {i: {'text': str(i)} for i in range(40)}
    hits = Retrieval(index, reranker=reranker).retrieve('terms', config, tenant_id='t1', **kwargs)
    assert (index.asked, reranker.got, len(hits)) == ([searched], searched, returned)
    assert hits[0]['text'] == str(searched - 1)


def test_emp_043_without_a_reranker_nothing_changes():
    index = OldIndex()
    Retrieval(index).retrieve('terms', {'rag_candidates': 50}, tenant_id='t1')
    assert index.asked == [5]


def test_a_hit_carries_the_fields_of_a_citation():
    index = InMemoryVectorIndex()
    Indexing(index).ingest([{'id': 'd', 'text': 'terms', 'source': 's3://b/a.pdf', 'page': 4}], tenant_id='t1')
    hit, = Retrieval(index).retrieve('terms', tenant_id='t1')
    assert (hit['source'], hit['page'], 'version' in hit) == ('s3://b/a.pdf', 4, False)


# ------------------------------------------------------------------ critical evaluation cases (E2A-073)
def gate(tmp_path, cases, scores, **config):
    """Ten cases; scores: case id -> one score or outcome per trial, others get 1.0."""
    (tmp_path / 'evals').mkdir(exist_ok=True)
    (tmp_path / 'src').mkdir(exist_ok=True)
    (tmp_path / 'evals' / 'golden.json').write_text(json.dumps(cases))
    left = {name: iter(values) for name, values in scores.items()}

    class Gate(ProjectReleaseGate):
        def _score_case(self, case): return next(left[case['id']]) if case['id'] in left else 1.0
    made = Gate(root=tmp_path, run_tests=False)
    return gate_report(made, made.run_pipeline({'release_gate_allow_missing_evals': True, **config}))


CASES = [{'id': f'c{i}', 'input': {}} for i in range(9)]
LEAK = EvalOutcome(0.0, passed=False, reason='tenant leak')


def test_e2a_073_a_failed_critical_case_fails_the_gate_whatever_the_average(tmp_path):
    report = gate(tmp_path, CASES + [{'id': 'leak', 'critical': True}], {'leak': [LEAK]})
    assert report['status'] == 'FAILED' and report['rag_eval_score'] == pytest.approx(0.9)
    assert 'leak (0 of 1 trials passed: tenant leak)' in report['error'] and 'ragas_gate' not in report['stages']


def test_e2a_073_a_critical_case_must_pass_in_every_trial(tmp_path):
    cases = CASES + [{'id': 'leak', 'critical': True}]
    report = gate(tmp_path, cases, {'leak': [1.0, 1.0, 0.0]}, eval_trials=3)
    assert report['status'] == 'FAILED' and '2 of 3 trials passed' in report['error']
    assert gate(tmp_path, cases, {'leak': [1.0] * 3}, eval_trials=3)['status'] == 'SUCCESS'


def test_e2a_073_a_threshold_does_not_turn_a_failed_check_into_a_pass(tmp_path):
    cases = CASES + [{'id': 'leak', 'critical': True, 'threshold': 0.8}]
    almost = lambda passed: [EvalOutcome(0.9, passed=passed, reason='' if passed else 'tenant leak')]
    assert gate(tmp_path, cases, {'leak': almost(False)})['status'] == 'FAILED'
    assert gate(tmp_path, cases, {'leak': almost(None)})['status'] == 'SUCCESS'


def test_e2a_073_without_the_mark_the_result_is_the_same_and_the_report_lists_the_case(tmp_path):
    report = gate(tmp_path, CASES + [{'id': 'leak'}], {'leak': [LEAK]})
    assert report['status'] == 'SUCCESS' and report['rag_eval_score'] == pytest.approx(0.9)
    assert report['evidence']['evaluation'][-1] == {'case': {'id': 'leak'}, 'score': 0.0, 'reasons': ['tenant leak']}
    assert report['evidence']['failed_cases'] == [{'case': 'leak', 'critical': False, 'score': 0.0, 'passed_trials': 0,
                                                   'trials': 1, 'reasons': ['tenant leak']}]


def test_e2a_073_a_misspelled_mark_is_not_ignored(tmp_path):
    report = gate(tmp_path, CASES + [{'id': 'leak', 'critical': 'yes'}], {})
    assert report['status'] == 'FAILED' and 'critical must be true or false' in report['error']


@pytest.mark.parametrize('scores, status', [([float('nan')], 'FAILED'), ([1.0], 'SUCCESS')])
def test_e2a_073_nan_is_no_pass(tmp_path, scores, status):
    assert gate(tmp_path, CASES + [{'id': 'leak', 'critical': True}], {'leak': scores})['status'] == status


def test_e2a_073_a_critical_case_that_was_never_scored_fails_the_gate(tmp_path):
    class Own(ProjectReleaseGate):
        def _run_rag_eval(self, config, **kwargs): return 0.95

    class Reports(ProjectReleaseGate):
        def _run_rag_eval(self, config, **kwargs):
            self.evidence['failed_cases'] = []
            return 0.95

    def run(made, text):
        (tmp_path / 'evals' / 'golden.json').write_text(text)
        return made(root=tmp_path, run_tests=False).run_pipeline({'release_gate_allow_missing_evals': True})
    (tmp_path / 'evals').mkdir()
    (tmp_path / 'src').mkdir()
    marked = json.dumps(CASES + [{'id': 'leak', 'critical': True}])
    report = run(Own, marked)
    assert report['status'] == 'FAILED' and 'leak (no result' in report['error']
    assert run(Reports, marked)['status'] == run(Own, json.dumps(CASES))['status'] == run(Own, '{"own": 1}')['status'] == 'SUCCESS'
