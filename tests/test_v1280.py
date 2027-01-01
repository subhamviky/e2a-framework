"""v1.28.0: one record per model call, DLP for parsed output, every text through the classifier, tables of the
in-memory store, the user's token for gateway tools, and the claim and secret scan of the build pipeline."""
import asyncio
import contextvars
import json
import logging
import subprocess
import sys
import threading
import traceback

from unittest.mock import ANY

import pytest

from e2a import (DLP_MARKER, ApprovalStage, BaseAgent, BaseGovernanceFramework, BaseLLMAgentService, BaseObservability, BaseWorkflow,
                 FirewallRefusal, GuardrailVerdict, ManagedGuardrailEgressStage, ManagedGuardrailStage, ModelRefusal, ModelResult,
                 NFRViolationError, RedactionStage, RequestContext, RestToolService, Step, Steps, Usage, compile_redactions, gateway_user,
                 unknown_config_keys)
from e2a.core import PhysicalOutcome
from e2a.context import MessageLog, ModifyAccess, ReadAccess
from e2a_inmemory_adapters import InMemoryCheckpointStore, InMemoryIdempotencyStore, InMemoryTransactionalStore
from test_smoke_scripts import REFERENCE
from test_cqrs_governance import Orchestrator, governance
from test_v1230 import G2C, aidlc  # noqa: F401  (the fixture)
from test_v1220 import Orders, command, cqrs_config
from test_v1230 import gate as release_gate
from test_v1250 import ASK, Service

SSN, CARD = '123-45-6789', '4111 1111 1111 1111'


class Recorder(BaseObservability):
    """Keeps what core reports: the records of model calls, the metrics and the spans."""

    def __init__(self):
        self.records, self.metrics, self.spans, self.logs = [], [], [], []

    def record_inference(self, attributes, config=None, **kwargs):
        self.records.append(attributes)
        super().record_inference(attributes, config, **kwargs)

    def span(self, kind, name, attributes=None):
        recorder = self

        class Handle:
            def __init__(self): self.seen = dict(attributes or {}, kind=kind)
            def __enter__(self): recorder.spans.append(self.seen); return self
            def __exit__(self, *a): return False
            def set_attributes(self, more): self.seen.update(more)
            def record_error(self, error_type, message=None): self.seen['error'] = (error_type, message)
        return Handle()

    def _emit_counter(self, name, value, dimensions=None, config=None, **kwargs):
        self.metrics.append((name, value, (dimensions or {}).get('model')))
    _emit_histogram = _emit_counter

    def _ship_logs(self, enriched_logs, config, **kwargs): self.logs.extend(enriched_logs)
    def _emit_metrics(self, metrics, config, **kwargs): pass
    def _export_traces(self, correlation_id, logs, config, **kwargs): pass

    def total(self, name):
        return sum(value for metric, value, _ in self.metrics if metric == name)


def infer(service, config=None, **kwargs):
    return asyncio.run(service.process_inference(ASK, config, tenant_id='t1', **kwargs))


def stream(service, config=None, **kwargs):
    async def read():
        return [piece async for piece in service.process_inference_stream(ASK, config, tenant_id='t1', **kwargs)]
    return asyncio.run(read())


# ------------------------------------------------------------------ one record per call (E2A-085)
PRICES = {'big': {'input_per_mtok': 100.0, 'output_per_mtok': 100.0}, 'small': {'input_per_mtok': 1.0, 'output_per_mtok': 2.0}}
SMALL_COST = (1000 * 1 + 500 * 2) / 1e6


class Routed(BaseLLMAgentService):
    """The model 'big' fails or refuses; every other model answers with 1000 + 500 tokens."""
    first = None

    async def _dispatch_upstream_call(self, messages, model_id, temperature, max_tokens, tools, stop_sequences,
                                      cache_handle, config, **kwargs):
        if model_id == 'big' and self.first == 'refusal':
            return ModelResult(text='no', stop_reason='refusal')
        if model_id in ('big', 'broken'):
            raise ConnectionError('down')
        return ModelResult(text=f'from {model_id}', usage=Usage(1000, 500))

    async def _dispatch_upstream_stream(self, messages, model_id, temperature, max_tokens, config, **kwargs):
        yield 'text'
        yield ModelResult(usage=Usage(1000, 500))


ROUTE = {'enable_semantic_cache': False, 'llm_max_retries': 0, 'model_id': 'big', 'model_price_table': PRICES}


@pytest.mark.parametrize('kind', ['transient', 'refusal'])
def test_e2a_085_a_routed_answer_is_recorded_once_for_the_model_that_answered(kind):
    engine, service = Recorder(), Routed()
    service.first = kind
    out = infer(service, {**ROUTE, 'observability_engine': engine, 'model_routes': [{'on': [kind], 'to': 'small'}]},
                agent_name='triage', workflow_step='s1')
    assert out['cost_usd'] == pytest.approx(SMALL_COST) and out['fallback_from']['model_id'] == 'big'
    assert len(engine.records) == 1
    record = engine.records[0]
    assert record['gen_ai.request.model'] == 'small' and record['e2a.cost_usd'] == out['cost_usd']
    assert record['e2a.fallback_from'] == 'big' and record['e2a.agent'] == 'triage' and record['e2a.workflow_step'] == 's1'
    assert engine.total('e2a.llm.tokens') == 1500 and engine.total('e2a.llm.inference_total') == 1
    assert engine.total('e2a.llm.cost_usd') == pytest.approx(SMALL_COST)
    outer, inner = [s for s in engine.spans if s['kind'] == 'model']           # nor do the spans add up to twice
    assert 'gen_ai.usage.input_tokens' not in outer and 'e2a.cost_usd' not in outer
    assert outer['e2a.fallback_from'] == 'big' and outer['e2a.status'] == 'SUCCESS'
    assert inner['gen_ai.usage.input_tokens'] == 1000


def test_e2a_085_a_route_to_another_service_uses_the_prices_and_the_engine_of_the_first():
    engine = Recorder()
    target = Routed({'enable_semantic_cache': False})
    first = Routed({**ROUTE, 'observability_engine': engine,
                    'model_routes': [{'on': ['transient'], 'llm_service': target, 'to': 'small'}]})
    out = infer(first)
    assert out['cost_usd'] == pytest.approx(SMALL_COST) and len(engine.records) == 1
    own, target._config['model_price_table'] = Recorder(), {'small': {'input_per_mtok': 7.0}}
    target._config['observability_engine'] = own                               # its own settings win
    assert infer(first)['cost_usd'] == pytest.approx(0.007) and len(own.records) == 1 and len(engine.records) == 1


def test_e2a_085_a_route_that_fails_too_is_recorded_as_failed_and_costs_nothing():
    engine = Recorder()
    out = infer(Routed(), {**ROUTE, 'observability_engine': engine, 'model_routes': [{'on': ['transient'], 'to': 'broken'}]})
    assert out['status'] == 'FAILED' and engine.total('e2a.llm.tokens') == engine.total('e2a.llm.cost_usd') == 0
    assert [r['gen_ai.request.model'] for r in engine.records] == ['broken', 'big']


def test_e2a_085_a_stream_is_recorded_once_for_its_model():
    engine = Recorder()
    out = stream(Routed(), {**ROUTE, 'model_id': 'small', 'observability_engine': engine}, include_result=True)
    assert out[-1]['cost_usd'] == pytest.approx(SMALL_COST) and len(engine.records) == 1
    assert engine.records[0]['gen_ai.request.model'] == 'small' and engine.total('e2a.llm.tokens') == 1500


# ------------------------------------------------------------------ a failed stream (E2A-093)
@pytest.mark.parametrize('pieces, status, error', [
    ([TimeoutError('down')], 'FAILED', TimeoutError), (['some text ' * 30, ConnectionError('cut')], 'FAILED', ConnectionError),
    ([ModelRefusal('p', 'm1', 'no', 'violence')], 'REFUSED', ModelRefusal)])
def test_e2a_093_a_failed_stream_is_recorded_once_like_a_failed_call(pieces, status, error):
    engine, unary = Recorder(), Recorder()
    failed = []
    with pytest.raises(error):
        stream(Service(streams=[pieces]), {'observability_engine': engine, 'llm_max_retries': 0}, failed_keys=failed,
               correlation_id='c1', agent_name='triage')
    infer(Service(answer=pieces[-1]), {'observability_engine': unary, 'llm_max_retries': 0}, correlation_id='c1',
          agent_name='triage')
    assert engine.records == unary.records and len(engine.records) == 1 and failed == ['c1']
    assert engine.records[0]['e2a.status'] == status and engine.total('e2a.llm.inference_total') == 1


def test_e2a_093_a_strict_schema_failure_and_a_closed_stream():
    engine = Recorder()
    config = {'observability_engine': engine, 'structured_output_strict': True}
    with pytest.raises(ValueError):
        stream(Service(streams=[['{"a": 1}']]), config, include_result=True, response_schema={'type': 'array'})
    assert [r['e2a.status'] for r in engine.records] == ['FAILED']

    async def close_early():
        pieces = Service(streams=[['x' * 400, 'y' * 400]]).process_inference_stream(ASK, config, tenant_id='t1')
        await pieces.__anext__()
        await pieces.aclose()
    asyncio.run(close_early())
    assert len(engine.records) == 1                       # the reader stopped: nothing failed


@pytest.mark.parametrize('prices', [{}, {'model_price_table': {'m1': PRICES['small']}}])
def test_e2a_093_a_finished_stream_without_a_closing_result_is_recorded(prices):
    engine = Recorder()
    out = stream(Service(streams=[['x' * 400, 'y' * 400]]), {'observability_engine': engine, **prices}, agent_name='triage')
    assert ''.join(out) == 'x' * 400 + 'y' * 400 and len(engine.records) == 1
    record = engine.records[0]
    assert record['e2a.status'] == 'SUCCESS' and record['e2a.agent'] == 'triage' and record['e2a.usage.estimated'] is True
    assert record['gen_ai.usage.output_tokens'] == 201 and record['gen_ai.usage.input_tokens'] > 0
    assert ('e2a.cost_usd' in record) is bool(prices)
    assert [s['e2a.status'] for s in engine.spans] == ['SUCCESS']
    engine = Recorder()                                   # with a closing result: its own numbers, once
    stream(Service(streams=[['x', ModelResult(usage=Usage(10, 5))]]), {'observability_engine': engine})
    assert [(r['gen_ai.usage.input_tokens'], 'e2a.usage.estimated' in r) for r in engine.records] == [(10, False)]


# ------------------------------------------------------------------ DLP for parsed output (E2A-091)
ANSWER = {'name': 'Ann', 'ssn': SSN, 'lines': [{'note': f'card {CARD}', 'amount': 12.5, 'paid': True, 'due': None}]}
MASKED = {'name': 'Ann', 'ssn': '[REDACTED_BY_E2A_DLP]',
          'lines': [{'note': 'card [REDACTED_BY_E2A_DLP]', 'amount': 12.5, 'paid': True, 'due': None}]}
SCHEMA = {'type': 'object', 'required': ['ssn'], 'properties': {'ssn': {'type': 'string'}}}


@pytest.mark.parametrize('streamed', [False, True])
def test_e2a_091_parsed_output_is_masked_like_the_text(streamed):
    text = json.dumps(ANSWER)
    service = Service(answer=ModelResult(text=text), streams=[[text[:30], text[30:]]])
    out = stream(service, include_result=True, response_schema=SCHEMA)[-1] if streamed else infer(service, response_schema=SCHEMA)
    assert out['structured_output'] == MASKED and json.loads(out['text']) == MASKED and out['dlp_redactions'] == 2
    assert out['structured_output_valid'] is True and 'schema_errors' not in out and out['physical_success']
    off = infer(service, {'dlp_enabled': False}, response_schema=SCHEMA)
    assert off['structured_output'] == ANSWER


PAYEE = {'type': 'object', 'properties': {'payee_ref': {'type': 'string', 'pattern': r'^\d{16}$'}}}
PAYMENT = {'payee_ref': '4111111111111111', 'amount': 5}


@pytest.mark.parametrize('streamed', [False, True])
def test_e2a_091_a_value_that_masking_broke_is_not_valid(streamed):
    text = json.dumps(PAYMENT)
    service = Service(answer=ModelResult(text=text), streams=[[text]])

    def ask(**config):
        return stream(service, config, include_result=True, response_schema=PAYEE)[-1] if streamed else infer(service, config, response_schema=PAYEE)
    out = ask()
    assert out['structured_output']['payee_ref'] == DLP_MARKER and out['structured_output_valid'] is False
    assert out['physical_success'] is False and 'payee_ref' in out['schema_errors'][0] and PAYMENT['payee_ref'] not in repr(out)
    assert ask(dlp_enabled=False)['structured_output_valid'] is True
    if streamed:
        with pytest.raises(ValueError, match='does not match the schema'):
            ask(structured_output_strict=True)
    else:
        assert ask(structured_output_strict=True)['status'] == 'FAILED'
        cached = Cached()
        cached.stored = {'status': 'SUCCESS', 'structured_output': dict(PAYMENT), 'structured_output_valid': True, 'physical_success': True}
        hit = infer(cached, {'enable_semantic_cache': True}, response_schema=PAYEE)
        assert hit['cached_semantic_hit'] and hit['structured_output_valid'] is False and hit['physical_success'] is False


@pytest.mark.parametrize('payload', [{'payee': DLP_MARKER}, {'lines': [{'note': f'to {DLP_MARKER}!'}]}, {DLP_MARKER: 1}, {'s': {DLP_MARKER}}])
def test_e2a_091_a_masked_value_reaches_no_material_tool(payload):
    config, look, post, engine = flow()

    class Pay(Post):
        def _prepare(self, state, ctx, io_read, agent_log): pass
        def _act(self, state, ctx, io_modify): return [io_modify.call('post', payload)]

    class Paying(Posting):
        def _build_workflow(self, ctx): return Steps(Step('post', Pay(), material=True))
    with gateway_user(TOKEN, tenant_id='t1'):
        out = Paying().execute({'tenant_id': 't1'}, config)
        assert out['outcome'] == 'NOT_COMMITTED' and post.sent == []
        assert out['trajectory'][0]['status'] == 'MASKED_PAYLOAD'
        ctx = RequestContext.begin(tenant_id='t1', idempotency_key='k')
        refused = asyncio.run(ModifyAccess(ctx, tools={'post': post}).acall('post', payload))
        assert refused['outcome'] == 'NOT_COMMITTED' and refused['physical_success'] is False and post.sent == []
        ReadAccess(ctx, tools={'look': look}).call('look', payload)               # a read changes nothing
    assert len(look.sent) == 1
    direct = asyncio.run(post.execute(payload, {}, tenant_id='t1', gateway_token='x', idempotency_key='k'))     # as an MCP server calls it
    assert direct['outcome'] == 'NOT_COMMITTED' and post.sent == []


def test_e2a_091_nothing_that_quotes_the_output_shows_it():
    log, failed = [], []
    wrong = {'type': 'object', 'properties': {'ssn': {'enum': ['x']}}}
    out = infer(Service(answer={'text': json.dumps({'ssn': SSN})}), response_schema=wrong)
    assert out['structured_output_valid'] is False and SSN not in json.dumps(out)
    out = infer(Service(answer={'text': f'no JSON {SSN}'}), response_schema=wrong)
    assert SSN not in json.dumps(out) and 'raw' in out['structured_output']
    out = infer(Service(answer={'text': json.dumps({'ssn': SSN})}), {'structured_output_strict': True},
                response_schema=wrong, message_log=log, failed_keys=failed)
    assert out['status'] == 'FAILED' and SSN not in json.dumps(out) + json.dumps(log)


# ------------------------------------------------------------------ a semantic cache hit (E2A-096)
class Cached(Service):
    stored = None

    async def _check_semantic_cache(self, messages, config, tenant_id=None, **kwargs):
        return self.stored

    async def _store_semantic_cache(self, messages, payload, config, tenant_id=None, **kwargs):
        self.stored = payload


class Answer(BaseAgent):
    def _build_messages(self, state, ctx): return ASK
    def _evaluate_output(self, response, state, ctx): return 1.0
    def _fallback(self, state, ctx): return {}


def test_e2a_096_a_cache_hit_costs_the_agent_and_the_reports_nothing():
    service = Cached(ModelResult(text='due: 5', usage=Usage(1000, 500), raw_metadata={'request': 'r1'}))
    engine = Recorder()
    config = {'llm_service': service, 'enable_semantic_cache': True, 'observability_engine': engine,
              'model_price_table': {'m1': PRICES['small']}}
    state = Answer().run({'tenant_id': 't1'}, config)
    assert state['cumulative_tokens_used'] == 1500 and engine.total('e2a.llm.tokens') == 1500
    state = Answer().run({'tenant_id': 't1', 'cumulative_tokens_used': 40}, config)
    assert state['response']['cached_semantic_hit'] and state['response']['text'] == 'due: 5'
    assert state['cumulative_tokens_used'] == 40 and state['response']['metadata']['tokens_used'] == 0
    assert not {'usage', 'cost_usd'} & set(state['response']) and 'e2a.cost_usd' not in engine.records[-1]
    assert engine.total('e2a.llm.tokens') == 1500 and engine.total('e2a.llm.cost_usd') == pytest.approx(SMALL_COST)
    assert service.stored['usage']['input_tokens'] == 1000 and service.stored['metadata']['tokens_used'] == 1500


def test_e2a_091_an_entry_stored_before_the_upgrade_is_masked_when_it_is_used():
    service = Cached()
    service.stored = {'status': 'SUCCESS', 'text': 'x', 'structured_output': {'ssn': SSN}}
    out = infer(service, {'enable_semantic_cache': True})
    assert out['cached_semantic_hit'] and SSN not in json.dumps(out) and service.stored['structured_output'] == {'ssn': SSN}


# ------------------------------------------------------------------ the classifier (E2A-088)
class Classifier(ManagedGuardrailStage):
    def _screen(self, text, ctx):
        self.__dict__.setdefault('asked', []).append(text)
        if 'boom' in text:
            raise RuntimeError('classifier down')
        return GuardrailVerdict('attack' not in text, ['prompt_attack'], sanitized=text.replace('4111', '****'))


@pytest.mark.parametrize('config', [{}, {'guardrail_fields': ['query', 'note']}])
@pytest.mark.parametrize('field, value', [
    ('query', 'attack'), ('email_body', 'an attack'), ('email', {'headers': {}, 'body': 'an attack'}),
    ('lines', [{'text': 'ok'}, {'text': 'an attack'}]), ('extra', {'an attack': 1}), ('response', 'an attack')])
def test_e2a_088_every_text_is_screened(config, field, value):
    with pytest.raises(FirewallRefusal, match='prompt_attack'):
        Classifier(config).check({'query': 'What is due?', field: value}, None, MessageLog())
    with pytest.raises(FirewallRefusal, match='unavailable'):
        Classifier(config).check({'query': 'hi', 'mail': {'body': 'boom'}}, None, MessageLog())


def test_e2a_088_masking_stays_with_the_named_fields():
    state = {'query': 'card 4111', 'note': 'card 4111 b', 'order': {'card': '4111 c'}}
    assert Classifier().check(dict(state), None, MessageLog()) == {**state, 'query': 'card ****'}
    named = Classifier({'guardrail_fields': ['note']}).check(dict(state), None, MessageLog())
    assert named == {**state, 'note': 'card **** b'}


def test_e2a_088_trusted_fields_and_what_is_not_sent():
    stage = Classifier({'guardrail_trusted_fields': ['policy_text', 'mail.signature']})
    state = {'query': 'hi', 'again': 'hi', 'policy_text': 'attack', 'mail': {'signature': 'attack', 'body': 'ok'},
             'tenant_id': 'attack-7', 'trajectory': [{'args': {'x': 'attack'}}], 'amount': '12.50', 'due': '2026-12-28'}
    assert stage.check(dict(state), None, MessageLog()) == state
    assert sorted(stage.asked) == ['hi', 'ok']            # one call for each different text
    with pytest.raises(TypeError, match='guardrail_trusted_fields'):
        Classifier({'guardrail_trusted_fields': 'policy_text'})


def test_e2a_088_masking_that_is_not_applied_is_logged_without_the_text():
    log = MessageLog()
    state = {'query': 'card 4111', 'copy': 'card 4111', 'order': {'lines': [{'note': 'card 4111 b'}], '4111 x': {'n': 'card 4111 c'}}, 'ok': 'fine'}
    assert Classifier().check(dict(state), None, log) == {**state, 'query': 'card ****'}
    lost = [e for e in log.entries if e['event'] == 'guardrail_not_masked']
    assert sorted(e['field'] for e in lost) == ['copy', 'order.(field name)', 'order.(field name).n', 'order.lines.note']
    assert '4111' not in repr(log.entries) and {e['level'] for e in lost} == {'WARN'}


@pytest.mark.parametrize('made', [lambda v: Classifier({'guardrail_fail_open': v}), lambda v: Classifier(fail_open=v)])
def test_e2a_088_a_text_that_says_no_does_not_open_the_gate(made):
    assert made('false').fail_open is False and made('no').fail_open is False and made('true').fail_open is True
    with pytest.raises(ValueError, match='guardrail_fail_open'):
        made('flase')


# ------------------------------------------------------------------ tables of the in-memory store (E2A-089)
def test_e2a_089_each_table_has_its_own_rows_and_fences():
    store = InMemoryTransactionalStore()
    a, b = {'table_or_collection_name': 'orders'}, {'table_or_collection_name': 'invoices'}
    assert store.put('k', 'order', **a) and store.get('k', **b) is None and store.get('k') is None
    assert store.put_if_version('k', 'invoice', None, fencing_token=9, **b).committed
    assert store.put_if_version('k', 'order 2', 1, fencing_token=3, **a).committed        # the other table's fence
    assert store.put_if_version('k', 'late', 1, fencing_token=8, **b).status == 'FENCED'
    assert store.get_versioned('k', **a) == ('order 2', 2) and store.get_versioned('k', **b) == ('invoice', 1)
    assert store.delete('k', **a) and not store.delete('k', **a) and store.get('k', **b) == 'invoice'
    store.put('k', 'plain')
    assert store.get('k', table_or_collection_name='default') == 'plain'       # as the cloud adapters


# ------------------------------------------------------------------ the user's token (E2A-090)
TOKEN = 'eyJhbGciOi.user-ann.s1gnature'


class Gateway(RestToolService):
    """A gateway tool with require_user, as e2a-managed-providers has it: no token, no call."""
    sends_user_token = True

    def __init__(self, material=False, answer=None):
        self.material, self.answer, self.sent = material, answer, []

    def _validate_input(self, payload, config=None, **kwargs):
        if not kwargs.get('gateway_token'):
            raise PermissionError('require_user is set, and the call has no gateway_token: nothing was sent')
        return True

    async def _send_request(self, endpoint, body, token=None, timeout=None, config=None, **kwargs):
        self.sent.append((kwargs['tenant_id'], kwargs['gateway_token']))
        await asyncio.sleep(0.01)
        if isinstance(self.answer, Exception):
            raise self.answer
        return {'physical_success': True, 'status': 200, **(self.answer or {})}


class Plain(Gateway):
    sends_user_token = False

    def _validate_input(self, payload, config=None, **kwargs):
        self.sent.append('gateway_token' in kwargs)
        return True

    async def _send_request(self, *args, **kwargs): return {'physical_success': True}


class Post(BaseAgent):
    def _build_messages(self, state, ctx): return None
    def _prepare(self, state, ctx, io_read, agent_log): state['seen'] = io_read.call('look', {'id': 1})
    def _act(self, state, ctx, io_modify): return [io_modify.call('post', {'amount': 5})]


class Posting(BaseWorkflow):
    def _build_workflow(self, ctx): return Steps(Step('post', Post(), material=True))
    def _generate_idempotency_key(self, state, ctx): return 'k1'
    def _handle_error(self, error, state, ctx): state.setdefault('errors', []).append(str(error))


def flow(**extra):
    look, post, engine = Gateway(), Gateway(material=True), Recorder()
    claims, checkpoints = InMemoryIdempotencyStore(), InMemoryCheckpointStore()
    config = {'tools': {'look': look, 'post': post}, 'idempotency_store': claims, 'checkpoint_store': checkpoints,
              'observability_engine': engine, 'retry_base_backoff': 0.0, **extra}
    return config, look, post, engine


def test_e2a_090_a_governed_workflow_sends_the_token_and_keeps_it_nowhere(caplog, capsys):
    caplog.set_level(logging.DEBUG)
    config, look, post, engine = flow()
    with gateway_user(TOKEN, tenant_id='t1'):
        out = Posting().execute({'tenant_id': 't1', 'requested_by': 'ann'}, config)
    assert out['outcome'] == 'COMMITTED' and look.sent == post.sent == [('t1', TOKEN)]
    assert out['trajectory'] and engine.spans and engine.logs and config['idempotency_store']._rec
    kept = [out, engine.spans, engine.logs, engine.records, engine.metrics, config['idempotency_store']._rec,
            {k: v for k, v in config.items() if isinstance(v, (str, dict))}]
    assert TOKEN not in repr(kept) + caplog.text + ''.join(capsys.readouterr())


def test_e2a_090_without_a_token_the_call_is_refused_as_before():
    config, look, post, engine = flow()
    out = Posting().execute({'tenant_id': 't1'}, config)
    assert out['failure']['error'] == 'PermissionError' and look.sent == post.sent == []


def test_e2a_090_the_token_ends_with_its_block_also_after_an_error_and_for_work_left_behind():
    ctx = RequestContext.begin(tenant_id='t1', idempotency_key='k')
    tool = Gateway()
    read = ReadAccess(ctx, tools={'look': tool})
    with pytest.raises(RuntimeError):
        with gateway_user(TOKEN, tenant_id='t1'):
            raise RuntimeError('x')
    with pytest.raises(PermissionError):
        read.call('look', {})

    async def left_behind():
        gone = asyncio.Event()

        async def later():
            await gone.wait()
            return await read.acall('look', {})
        with gateway_user(TOKEN, tenant_id='t1'):
            task = asyncio.create_task(later())           # copies the context, so also the block's variable
            await asyncio.sleep(0)
        gone.set()
        await task
    with pytest.raises(PermissionError):
        asyncio.run(left_behind())
    assert tool.sent == []


def test_e2a_090_requests_at_the_same_time_keep_their_own_tokens():
    tool = Gateway()

    async def request(tenant, token):
        read = ReadAccess(RequestContext.begin(tenant_id=tenant), tools={'look': tool})
        with gateway_user(token, tenant_id=tenant):
            for _ in range(3):
                await read.acall('look', {})

    async def both():
        await asyncio.gather(request('t1', 'ann'), request('t1', 'bob'), request('t2', 'eve'))
    asyncio.run(both())
    assert sorted(tool.sent) == [('t1', 'ann')] * 3 + [('t1', 'bob')] * 3 + [('t2', 'eve')] * 3

    seen = []
    with gateway_user(TOKEN, tenant_id='t1'):             # another request on another thread has none
        thread = threading.Thread(target=lambda: seen.append(Posting().execute({'tenant_id': 't1'}, flow()[0])))
        thread.start()
        thread.join()
    assert seen[0]['failure']['error'] == 'PermissionError'


def test_e2a_090_only_for_its_tenant_and_only_for_a_tool_that_sends_it():
    other = RequestContext.begin(tenant_id='t2', idempotency_key='k')
    nobody = RequestContext.begin(tenant_id=None, require_tenant=False)
    tool, plain, post = Gateway(), Plain(), Gateway(material=True)
    with gateway_user(TOKEN, tenant_id='t1'):
        for ctx in (other, nobody):
            with pytest.raises(PermissionError):
                ReadAccess(ctx, tools={'look': tool}).call('look', {})
        with pytest.raises(PermissionError):
            ModifyAccess(other, tools={'post': post}).call('post', {})
        ReadAccess(RequestContext.begin(tenant_id='t1'), tools={'look': plain}).call('look', {})
    assert tool.sent == post.sent == [] and plain.sent == [False]


@pytest.mark.parametrize('answer', [{'echo': {'headers': [f'Bearer {TOKEN}'], TOKEN: 1}}, ValueError(f'illegal header {TOKEN}'),
                                    PermissionError(f'denied for {TOKEN}'), RuntimeError(f'failed with {TOKEN}')])
def test_e2a_090_an_answer_or_an_error_that_repeats_the_token_is_masked(answer, caplog):
    config, look, post, engine = flow()
    post.answer = answer
    with gateway_user(TOKEN, tenant_id='t1'):
        out = Posting().execute({'tenant_id': 't1'}, config)
    assert post.sent and TOKEN not in repr([out, engine.spans, engine.logs, config['idempotency_store']._rec]) + caplog.text


def test_e2a_090_a_paused_workflow_does_not_store_the_token():
    class Four(BaseGovernanceFramework):
        stages = [ApprovalStage(lambda state, ctx: True)]
    config, look, post, engine = flow(governance_engine=Four())
    with gateway_user(TOKEN, tenant_id='t1'):
        paused = Posting().execute({'tenant_id': 't1', 'requested_by': 'ann'}, config)
    assert paused['status'] == 'AWAITING_WEBHOOK' and len(look.sent) == 1
    assert config['checkpoint_store']._items and TOKEN not in repr([paused, config['checkpoint_store']._items])
    with gateway_user('of-bob', tenant_id='t1'):
        done = Posting().resume(paused['checkpoint_id'], {'approved': True, 'decided_by': 'bob'}, config, tenant_id='t1')
    assert done['outcome'] == 'COMMITTED' and post.sent == [('t1', 'of-bob')]


@pytest.mark.parametrize('token, tenant', [('', 't1'), (None, 't1'), ('a b', 't1'), ('a\n', 't1'), (b'a', 't1'), ('a', ''), ('a', None)])
def test_e2a_090_a_token_that_cannot_be_sent_is_refused_without_quoting_it(token, tenant):
    with pytest.raises(ValueError, match='gateway_user') as refused:
        with gateway_user(token, tenant_id=tenant):
            pass
    assert 'a b' not in str(refused.value)


def chained(kind):
    """An error whose own text is harmless; the token stands somewhere behind it."""
    outer = kind('the call failed')
    if kind is ExceptionGroup:
        return ExceptionGroup('the call failed', [ValueError(f'header {TOKEN}')])
    outer.__cause__ = RuntimeError('layer')
    outer.__cause__.__context__ = ConnectionError({'headers': (f'Bearer {TOKEN}',)})
    return outer


@pytest.mark.parametrize('kind', [ValueError, PermissionError, RuntimeError])
@pytest.mark.parametrize('use_async', [False, True])
def test_e2a_090_no_error_behind_the_error_has_the_token(kind, use_async):
    tool = Gateway(answer=chained(kind))
    tool.answer.retryable = True
    read = ReadAccess(RequestContext.begin(tenant_id='t1'), tools={'look': tool})
    with gateway_user(TOKEN, tenant_id='t1'):
        try:
            out = asyncio.run(read.acall('look', {})) if use_async else read.call('look', {})
        except (ValueError, PermissionError) as error:
            assert type(error) is kind and str(error) == 'the call failed' and error.retryable is True
            assert error.__cause__ is None and error.__context__ is None
            assert TOKEN not in ''.join(traceback.format_exception(error))
        else:
            assert kind is RuntimeError and TOKEN not in repr(out)
    tool.answer = kept = ValueError('nothing to hide')           # another error stays what it is
    if kind is ValueError:
        with gateway_user(TOKEN, tenant_id='t1'), pytest.raises(ValueError) as raised:
            read.call('look', {})
        assert raised.value is kept


def test_e2a_090_bytes_sets_and_objects_that_repeat_the_token_are_masked():
    raw = TOKEN.encode()
    tool = Gateway(answer={'b': b'x ' + raw, 'a': bytearray(raw), 's': {TOKEN, 'ok'}, 'f': frozenset({raw}), 'e': ValueError(TOKEN),
                           'n': {'deep': [(raw,)]}, 'fine': {1, 2}})
    with gateway_user(TOKEN, tenant_id='t1'):
        out = ReadAccess(RequestContext.begin(tenant_id='t1'), tools={'look': tool}).call('look', {})
    assert TOKEN not in repr(out) and out['b'] == b'x [USER_TOKEN]' and out['a'] == bytearray(b'[USER_TOKEN]')
    assert out['s'] == {'[USER_TOKEN]', 'ok'} and out['f'] == frozenset({b'[USER_TOKEN]'}) and out['fine'] == {1, 2}


def test_e2a_090_a_block_that_is_left_in_another_context_ends_without_an_error():
    def pieces():
        with gateway_user(TOKEN, tenant_id='t1'):
            yield 1
    first, second = contextvars.copy_context(), contextvars.copy_context()
    stream_of = pieces()
    assert first.run(next, stream_of) == 1
    second.run(stream_of.close)
    tool = Gateway()
    read = ReadAccess(RequestContext.begin(tenant_id='t1'), tools={'look': tool})
    for context in (first, second):
        with pytest.raises(PermissionError):
            context.run(read.call, 'look', {})
    assert tool.sent == []


# ------------------------------------------------------------------ the build pipeline (E2A-094, E2A-095)
def static_of(aidlc):
    checks = {name: lambda self, config, **kwargs: True for name in aidlc.module._PHASE_C_CHECKS}
    return type('Static', (aidlc.module.AIDLCStaticPipeline,), checks)()


@pytest.mark.parametrize('settle, phase', [('complete', 'REJECTED_CONFLICT'), ('fail', 'FAILED_FINAL')])
def test_e2a_094_a_claim_that_refuses_for_good_is_not_retryable(aidlc, settle, phase):  # noqa: F811
    class Store(InMemoryIdempotencyStore):
        def claim(self, key, config=None, **kw):          # one fingerprint for the claim that is already there
            return super().claim(key, config, **{**kw, **({} if settle == 'complete' else {'fingerprint': None})})
    store = Store()
    store.claim('aidlc:pay:python:?:?', tenant_id='t', owner='o', **({'fingerprint': 'other'} if settle == 'complete' else {}))
    if settle == 'complete':
        store.complete('aidlc:pay:python:?:?', {}, tenant_id='t', owner='o')
    else:
        store.fail('aidlc:pay:python:?:?', retryable=False, tenant_id='t', owner='o')
    static = static_of(aidlc)
    refused = aidlc.build(static_pipeline=static, idempotency_store=store)
    assert refused['phase_reached'] == phase and refused['success'] is False and refused['retryable'] is False
    assert G2C.built == 0 and refused['failed_keys'] == []


def test_e2a_094_a_claim_that_needs_recovery_is_not_retryable(aidlc):  # noqa: F811
    store = InMemoryIdempotencyStore()
    store.claim('aidlc:pay:python:?:?', tenant_id='t', owner='o')
    store.fail('aidlc:pay:python:?:?', retryable=False, outcome=PhysicalOutcome.UNKNOWN, tenant_id='t', owner='o')
    refused = aidlc.build(static_pipeline=static_of(aidlc), idempotency_store=store)
    assert refused['phase_reached'] == 'RECOVERY_REQUIRED' and refused['retryable'] is False and G2C.built == 0


def test_e2a_095_the_secret_scan_reads_the_build_and_not_the_current_folder(aidlc, tmp_path, monkeypatch):  # noqa: F811
    leak = 'KEY = "AKIA' + 'ABCDEFGHIJKLMNOP"\n'
    service, project, shared = tmp_path / 'service', tmp_path / 'project', tmp_path / 'common'
    for folder in (service / 'src', project / 'src', shared):
        folder.mkdir(parents=True)
    (service / 'src' / 'own.py').write_text(leak)
    monkeypatch.chdir(service)
    static = static_of(aidlc)

    def build(**config):
        G2C.answer = {'success': True, 'status': 'generated', 'generated_files': [str(project / 'src' / 'agent.py'), str(shared / 'gen.py')],
                      'abstract_class_path': str(shared / 'base.py'), 'scaffold_result': {'success': True, 'project_root': str(project)}}
        return aidlc.build(static_pipeline=static, fleet_replica_count=1, **config)
    assert build()['success']
    (project / 'src' / 'agent.py').write_text(leak)
    (shared / 'gen.py').write_text(leak)
    (shared / 'other_project.py').write_text(leak)        # beside this build's file, and not a part of it
    found = build()['pipeline_report']['secret_findings']
    assert found == [f'{project / "src" / "agent.py"}:1: aws_access_key_id', f'{shared / "gen.py"}:1: aws_access_key_id']
    assert build(secret_scan_paths=[])['success']         # switched off
    G2C.answer = {'success': True, 'status': 'generated'}
    assert aidlc.build(static_pipeline=static, fleet_replica_count=1)['success']


def files_of(folder):
    return {'success': True, 'status': 'generated', 'scaffold_result': {'success': True, 'project_root': str(folder)}}


def test_e2a_095_a_reported_folder_is_read_without_what_was_installed(aidlc, tmp_path):  # noqa: F811
    leak = 'KEY = "AKIA' + 'ABCDEFGHIJKLMNOP"\n'
    project = tmp_path / 'target' / 'project'             # the skipped names count only inside the project
    skipped = ('.venv', 'venv', 'node_modules', '.git', 'target', '__pycache__')
    for name in (*skipped, 'pkg/node_modules', 'src/target', 'src'):
        (project / name / 'deep').mkdir(parents=True)
        (project / name / 'deep' / 'a.py').write_text(leak)
    (project / '.env').write_text(leak)
    (project / 'venv.py').write_text(leak)

    def findings(**more):
        G2C.answer = {**files_of(project), **more}
        found = aidlc.build(static_pipeline=static_of(aidlc), fleet_replica_count=1)['pipeline_report']['secret_findings']
        return [line.split(':')[0].removeprefix(f'{project}/') for line in found]
    below = ['.env', 'pkg/node_modules/deep/a.py', 'src/deep/a.py', 'src/target/deep/a.py', 'venv.py']      # skipped only at the top
    assert findings() == below
    # a file that the build names itself is read wherever it stands, and only once
    named = [str(project / 'target' / 'deep' / 'a.py'), str(project / 'src' / 'deep' / 'a.py')]
    assert findings(generated_files=named) == [*below, 'target/deep/a.py']


def scan(aidlc, project, **answer):  # noqa: F811
    G2C.answer = {**files_of(project), **answer}
    out = aidlc.build(static_pipeline=static_of(aidlc), fleet_replica_count=1)
    events = {e['event']: e for e in out['message_log'] if e['event'].startswith('secret_scan')}
    return out['pipeline_report']['secret_findings'], events


def test_e2a_095_a_linked_folder_is_not_followed_out_of_the_project_and_is_reported(aidlc, tmp_path):  # noqa: F811
    leak, project, outside = 'KEY = "AKIA' + 'ABCDEFGHIJKLMNOP"\n', tmp_path / 'project', tmp_path / 'outside'
    for folder in (project / 'src', project / '.venv', outside):
        folder.mkdir(parents=True)
        (folder / 'a.py').write_text(leak if folder != project / 'src' else 'ok = 1\n')
    (project / 'src' / 'inside').symlink_to(project / 'src', target_is_directory=True)
    found, events = scan(aidlc, project)
    assert found == [] and events == {}                   # a link to what is read anyway
    (project / 'src' / 'shared').symlink_to(outside, target_is_directory=True)
    (project / 'src' / 'hidden').symlink_to(project / '.venv', target_is_directory=True)
    found, events = scan(aidlc, project)
    assert found == [] and set(events) == {'secret_scan_not_read'} and events['secret_scan_not_read']['level'] == 'WARN'
    assert sorted(events['secret_scan_not_read']['folders']) == [str(project / 'src' / 'hidden'), str(project / 'src' / 'shared')]


def test_e2a_095_the_files_of_a2c_are_read_and_a_scan_of_nothing_is_a_warning(aidlc, tmp_path, monkeypatch):  # noqa: F811
    leak, project = 'KEY = "AKIA' + 'ABCDEFGHIJKLMNOP"\n', tmp_path / 'project'
    (project / 'target').mkdir(parents=True)
    (project / 'target' / 'infra.tf').write_text(leak)
    assert scan(aidlc, project) == ([], {'secret_scan_read_nothing': ANY})       # only a skipped folder
    assert set(scan(aidlc, tmp_path / 'not here')[1]) == {'secret_scan_read_nothing'}
    monkeypatch.setattr(aidlc.module, 'SDLCWorkflow', type('A2C', (), {
        '__init__': lambda self, config=None: None, 'execute': lambda self, request, config: {'artifacts': {'target/infra.tf': 'v1'}}}))
    monkeypatch.setattr(aidlc.module, 'DevPlatformValidationService', type('V', (), {'validate': lambda self, *a, **k: {'valid': True, 'errors': []}}))
    G2C.answer = {'success': True, 'status': 'generated', 'scaffold_result': {
        'success': True, 'project_root': str(project), 'dev_request': {'project_root': str(project)}}}
    request = {'tenant_id': 't', 'context': {'project_name': 'pay', 'runtime': 'python'}, 'prompt': {},
               'harness': {'generator_type': 'e2a_inherited'}, 'a2c_sdlc': {'enabled': True}}
    out = aidlc.module.AIDLCPipelineOrchestrator().execute_pipeline(request, {'static_pipeline': static_of(aidlc), 'fleet_replica_count': 1})
    assert out['pipeline_report']['secret_findings'] == [f'{project}/target/infra.tf:1: aws_access_key_id']


# ------------------------------------------------------------------ what the clean-up left (E2A-099)
SCAFFOLD = {'success': False, 'status': 'unknown', 'project_root': '/work/pay'}
FAILED = {'success': False, 'status': 'scaffold_failed', 'scaffold_result': SCAFFOLD}
WRITTEN = {'success': False, 'status': 'critic_threshold_not_met', 'scaffold_result': {'success': True, 'project_root': '/work/pay'},
           'generated_files': ['/work/pay/agent.py', '/common/base.py'], 'abstract_class_path': '/common/base.py'}


@pytest.mark.parametrize('answer, named', [
    (FAILED, ['/work/pay']), (WRITTEN, ['/work/pay/agent.py']),
    ({**FAILED, 'scaffold_result': {'success': False, 'status': 'unknown'}}, ['the scaffold of pay:python:?:? (no path was reported)']),
    ({**FAILED, 'scaffold_result': {**SCAFFOLD, 'status': 'conflict'}}, None),       # the files of another build
    (RuntimeError('g2c broke'), ['files of pay:python:?:? (Phase A stopped without a report)'])])
def test_e2a_099_the_result_and_the_dead_letter_name_what_the_clean_up_left(aidlc, monkeypatch, caplog, answer, named):  # noqa: F811
    def generate(self, request, config):
        if isinstance(answer, Exception):
            raise answer
        return dict(answer)
    monkeypatch.setattr(G2C, 'generate', generate)
    store = InMemoryIdempotencyStore()
    failed = aidlc.build(static_pipeline=static_of(aidlc), idempotency_store=store, dlq_queue_url='q')
    assert failed.get('files_may_remain') == named and not failed['success']
    first, second = [m for m in caplog.messages if m.startswith('DLQ')]
    assert first.startswith('DLQ dispatch') and 'files_may_remain' not in first     # as before, and before the clean-up
    assert ('files_may_remain' in second) is bool(named) and (not named or named[0] in second)
    assert [e['files'] for e in failed['message_log'] if e['event'] == 'pipeline_files_may_remain'] == ([named] if named else [])
    assert store.state_of('aidlc:pay:python:?:?', 't') == 'FAILED_RETRYABLE'     # the claim is released, as before


def test_e2a_099_only_what_was_not_deleted_is_named(aidlc, caplog):  # noqa: F811
    class Half(aidlc.module.AIDLCSagaCompensator):
        def _delete_scaffold(self, result, config): return 'scaffold_deleted'
    G2C.answer = {**FAILED, 'generated_files': ['/elsewhere/agent.py']}
    assert aidlc.build(static_pipeline=static_of(aidlc), saga_compensator=Half())['files_may_remain'] == ['/elsewhere/agent.py']

    class Full(Half):
        def _delete_inherited_class(self, result, config): return 'inherited_class_deleted'
    assert 'files_may_remain' not in aidlc.build(static_pipeline=static_of(aidlc), saga_compensator=Full())

    class Broken(Half):
        def _delete_inherited_class(self, result, config): raise ConnectionError('object store down')
    failed = aidlc.build(static_pipeline=static_of(aidlc), saga_compensator=Broken(), dlq_queue_url='q')
    assert failed['files_may_remain'] == ['/elsewhere/agent.py'] and failed['retryable'] is False
    assert '/elsewhere/agent.py' in [m for m in caplog.messages if m.startswith('DLQ')][-1]


@pytest.mark.parametrize('phase, more, named', [
    ('FAILED_A2C', {'sdlc_result': {'artifacts': {'src/a.py': 'v1'}}}, ['/work/pay/src/a.py']),
    ('FAILED_A2C', {'sdlc_result': {'response': {'artifacts': {'src/a.py': 'v1'}}}}, ['/work/pay/src/a.py']),
    ('A2C_DONE', {'sdlc_result': {'artifacts': {'src/a.py': 'v1'}}}, ['/work/pay/src/a.py']),
    ('A2C_DONE', {'sdlc_result': {'status': 'REPLAYED', 'response': {'artifacts': {'src/a.py': 'v1'}}}}, None),
    ('FAILED_A2C', {'sdlc_result': {'errors': ['bad']}}, None),                  # A2C wrote nothing
    ('FAILED_A2C', {'sdlc_result': {'artifacts': {'src/a.py': 'v1'}}, 'a2c_wrote': False}, None),
    ('G2C_P0_DONE', {}, ['files of A2C in /work/pay (Phase B stopped without a report)'])])
def test_e2a_099_the_files_of_a2c_are_named_too(aidlc, phase, more, named):  # noqa: F811
    result = {'phase_reached': phase, 'build_key': 'k', 'dev_request': {'project_root': '/work/pay'}, **more}
    aidlc.module.AIDLCSagaCompensator().compensate(result, {})
    assert result.get('files_may_remain') == named


def test_e2a_099_an_orphaned_shared_class_is_named_when_nothing_deletes_it(aidlc):  # noqa: F811
    store = InMemoryTransactionalStore()
    store.put_if_version('artifact:/common/base.py', {'refs': ['k'], 'created_by': 'k', 'deleted': False}, None)
    result = {'phase_reached': 'G2C_P0_DONE', 'generator_result': {'generator_key': 'k', 'abstract_class_path': '/common/base.py'}}
    config = {'artifact_store': store, 'compensation_delete_orphan_abstract': True}
    assert aidlc.module.AIDLCSagaCompensator().compensate(result, config)['actions'] == ['abstract_class_delete_not_implemented']
    assert result['files_may_remain'] == ['/common/base.py']


# ------------------------------------------------------------------ the tenant quota of the CQRS profile (E2A-097)
@pytest.mark.parametrize('action', ['read', 'settle'])
@pytest.mark.parametrize('limit', [{'max_requests_per_window': 3}, {'io_max_requests_per_window': 3},
                                   {'io_config': {'max_requests_per_window': 3}}])
def test_e2a_097_the_tenant_quota_stops_a_request(action, limit):
    def run(used, limit):
        orchestrator = Orchestrator()
        state = {'tenant_id': 't1', 'action': action, 'sid': 'S1', **({} if used is None else {'cumulative_requests_in_window': used})}
        return orchestrator, orchestrator.execute(state, {'governance_engine': governance([]), **limit}, idempotency_key='k1')
    for used in (3, 4, float('nan')):
        orchestrator, out = run(used, limit)
        assert out['failed_keys'] == ['k1'] and orchestrator.commits == [] and 'quota' in out['error']
    for used, limit in ((2, limit), (None, limit), (10 ** 6, {})):               # below it, no count, no limit
        assert run(used, limit)[1]['failed_keys'] == []


def test_e2a_097_the_gate_takes_the_limit_as_documented_and_the_setting_is_known():
    gate, state = governance([]), {'cumulative_requests_in_window': 5}
    with pytest.raises(NFRViolationError, match='quota'):
        gate.enforce_governance_gate(dict(state), {'max_requests_per_window': 5})
    assert gate.enforce_governance_gate(dict(state), {'max_requests_per_window': 9}, {'max_requests_per_window': 1})     # io_config wins
    with pytest.raises(NFRViolationError):
        gate.enforce_governance_gate(dict(state), {}, {'max_requests_per_window': 0})
    assert unknown_config_keys({'max_requests_per_window': 5}) == []


def quota(used, limit=9, orders=None, config=None, **fields):
    orders, config = orders or Orders(), config or cqrs_config()
    state = {**command(**fields), 'cumulative_requests_in_window': used}
    if used == 'absent':
        del state['cumulative_requests_in_window']
    return orders, orders.execute(state, {**config, 'max_requests_per_window': limit})


def test_e2a_097_a_later_count_is_not_another_command():
    config, orders = cqrs_config(), Orders()
    assert quota(1, orders=orders, config=config, amount=5)[1]['failed_keys'] == []
    assert quota(2, orders=orders, config=config, amount=5)[1]['status'] == 'REPLAYED' and orders.commits == ['S1']
    config, orders = cqrs_config(), Orders()
    first, second = quota(1, orders=orders, config=config)[1], quota(2, orders=orders, config=config)[1]
    assert first['status'] == second['status'] == 'AWAITING_WEBHOOK' and first['checkpoint_id'] == second['checkpoint_id']
    assert len(config['checkpoint_store']._items) == 1


@pytest.mark.parametrize('used', ['9', ' 10 ', 'many', '', 'nan', -1, '-1', True, [], float('nan')])
def test_e2a_097_a_full_or_unreadable_count_is_refused_and_can_be_sent_again(used):
    config, orders = cqrs_config(), Orders()
    assert 'quota' in quota(used, orders=orders, config=config, amount=5)[1]['error']
    assert config['idempotency_store'].state_of('S1', 't1') == 'FAILED_RETRYABLE' and orders.commits == []
    assert quota('8', orders=orders, config=config, amount=5)[1]['failed_keys'] == [] and orders.commits == ['S1']


def test_e2a_097_a_missing_count_passes_with_a_warning_and_a_bad_limit_is_named(caplog):
    for used in ('absent', None):
        caplog.clear()
        assert quota(used, amount=5)[0].commits == ['S1'] and 'cumulative_requests_in_window' in caplog.text
    caplog.clear()
    assert quota('absent', limit=None, amount=5)[0].commits == ['S1'] and 'cumulative_requests' not in caplog.text
    config = cqrs_config()
    assert 'max_requests_per_window' in quota(1, limit='ten', config=config, amount=5)[1]['error']
    assert config['idempotency_store'].state_of('S1', 't1') == 'FAILED_RETRYABLE'
    assert quota(1, limit='9', amount=5)[0].commits == ['S1']


# ------------------------------------------------------------------ the release gate without cases (E2A-015)
@pytest.mark.parametrize('where', ['config', 'argument', 'profile'])
@pytest.mark.parametrize('word, status', [('false', 'INCOMPLETE'), ('no', 'INCOMPLETE'), ('0', 'INCOMPLETE'), (' OFF ', 'INCOMPLETE'),
                                          (0, 'INCOMPLETE'), ('true', 'SUCCESS'), ('Yes', 'SUCCESS'), (True, 'SUCCESS'),
                                          ('flase', 'FAILED'), (2, 'FAILED'), ([], 'FAILED')])
def test_e2a_015_a_text_that_says_no_does_not_open_the_release_gate(tmp_path, where, word, status):
    made, _ = release_gate(tmp_path)
    given = {'release_gate_allow_missing_evals': word}
    config = {'fleet_replica_count': 1, **{'config': given, 'argument': {}, 'profile': {'profile_settings': given}}[where]}
    report = made.run_pipeline(config, **(given if where == 'argument' else {}))
    assert report['status'] == status
    if status == 'FAILED':
        assert 'release_gate_allow_missing_evals' in report['error'] and report['stages'] == {}


# ------------------------------------------------------------------ masking on the way out (E2A-098)
CARDS = compile_redactions([{'name': 'card', 'pattern': r'4111( ?1111){3}', 'mask': '[CARD]'}])
OUT = {'text': f'card {CARD}', 'structured_output': {'lines': [{'card': CARD, 'amount': 12.5, 'ok': True}], 'pair': (CARD, 1)},
       'schema_errors': [f'{CARD!r} is not a number'], 'note': CARD}


def test_e2a_098_the_redaction_stage_masks_parsed_output():
    given = json.loads(json.dumps(OUT))
    out = RedactionStage(CARDS).redact(dict(given), {}, None, MessageLog())
    assert out == {'text': 'card [CARD]', 'structured_output': {'lines': [{'card': '[CARD]', 'amount': 12.5, 'ok': True}], 'pair': ['[CARD]', 1]},
                   'schema_errors': ["'[CARD]' is not a number"], 'note': CARD}
    assert given['structured_output']['pair'][0] == CARD                          # the caller's own copy is not changed
    assert RedactionStage(CARDS).redact({'structured_output': (CARD,)}, {}, None, None) == {'structured_output': ('[CARD]',)}
    only = RedactionStage(CARDS, fields=('text',)).redact(dict(given), {}, None, MessageLog())
    assert only == {**given, 'text': 'card [CARD]'}                               # what is set, stays
    assert RedactionStage(CARDS, ['note']).redact(dict(given), {}, None, None) == {**given, 'note': '[CARD]'}


def test_e2a_098_the_classifier_masks_and_refuses_parsed_output():
    screen = Classifier()
    out = ManagedGuardrailEgressStage(screen).redact(dict(OUT, structured_output={'a': [CARD, CARD], 'n': 1}), {}, None, MessageLog())
    masked = CARD.replace('4111', '****')
    assert out == {'text': f'card {masked}', 'structured_output': {'a': [masked, masked], 'n': 1},
                   'schema_errors': [f'{masked!r} is not a number'], 'note': CARD}
    assert screen.asked.count(CARD) == 1                                          # one call for each different text
    for bad in ({'structured_output': {'a': ['an attack']}}, {'schema_errors': ['an attack']}, {'structured_output': {'a': 'boom'}}):
        with pytest.raises(FirewallRefusal):
            ManagedGuardrailEgressStage(Classifier()).redact({'text': 'ok', **bad}, {}, None, MessageLog())
        assert ManagedGuardrailEgressStage(Classifier(), fields=('text',)).redact({'text': 'ok', **bad}, {}, None, MessageLog())


# ------------------------------------------------------------------ documents (E2A-092)
def test_e2a_092_the_environment_example_is_generated_from_the_registry():
    # in a new process: other tests register keys of their own
    made = subprocess.run([sys.executable, '-c', 'from e2a import env_example; print(env_example(), end="")'],
                          capture_output=True, text=True, check=True).stdout
    assert (REFERENCE / 'env.example').read_text(encoding='utf-8') == made


def test_a_pipeline_decides_which_missing_evaluations_it_accepts():
    from e2a.pipeline import NOT_CONFIGURED, BasePipeline

    class Pipeline(BasePipeline):
        asked = []
        def _run_static_security_scans(self, config, **kwargs): return True
        def _execute_test_suite(self, config, **kwargs): return True
        def _verify_scaffold_contracts(self, config, **kwargs): return True
        def _run_rag_eval(self, config, **kwargs): return NOT_CONFIGURED
        def _compile_artifact(self, name, config, **kwargs): return True
        def _run_dynamic_security_checks(self, config, **kwargs): return self.attacks
        def _execute_deployment_rollout(self, strategy, config, **kwargs): return {}
        def _allows_missing_evals(self, stages, config, **kwargs):
            self.asked.append(stages)
            return stages == ['ragas_gate']

    pipeline = Pipeline()
    for pipeline.attacks, status in ((True, 'SUCCESS'), (NOT_CONFIGURED, 'INCOMPLETE')):
        assert pipeline.run_pipeline({})['status'] == status
    assert pipeline.asked == [['ragas_gate'], ['ragas_gate', 'dynamic_security']]     # an override is asked once a run
    assert pipeline.run_pipeline({'release_gate_allow_missing_evals': 'ture'})['status'] == 'FAILED'
    assert pipeline.run_pipeline({'release_gate_allow_missing_evals': ''})['status'] == 'INCOMPLETE'
