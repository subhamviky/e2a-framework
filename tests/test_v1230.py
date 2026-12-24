"""v1.23.0: a check that could not run, a clean-up that did not happen and a setting that was not read are reported."""
import asyncio
import json
import logging
import sys
import threading
import types
from pathlib import Path

import pytest

import e2a
from e2a import (BaseGovernanceFramework, BaseRAGPipeline, BaseVectorIndex, BaseWorkflow, CapacityRefusal,
                 CapacityStage, CircuitBreaker, CommitResult, ConcurrencyConflict, Deadline, DehydrationInterrupt,
                 ModifyAccess, PagedIndex, PhysicalOutcome, ReadAccess, RequestContext, RestToolService, ResumeRefused,
                 Step, Steps, TurnBudget)
from e2a.config import ConfigKey, E2A_CONFIG, register_config_key
from e2a_inmemory_adapters import InMemoryCheckpointStore, InMemoryIdempotencyStore, InMemoryTransactionalStore

REFERENCE = str(Path(__file__).resolve().parent.parent / 'reference')


# ------------------------------------------------------------------ capacity (E2A-008)
def test_e2a_008_an_open_circuit_refuses_new_work():
    clock = [0.0]
    breaker = CircuitBreaker(failure_threshold=1, reset_seconds=10, clock=lambda: clock[0])
    stage = CapacityStage(breakers=[breaker])
    assert stage.check({'a': 1}, None, None) == {'a': 1}
    breaker.record_failure()
    with pytest.raises(CapacityRefusal) as refused:
        stage.check({}, None, None)
    assert refused.value.retryable is True
    clock[0] = 11                                   # half open: the probe must be able to get through
    assert stage.check({}, None, None) == {}


# ------------------------------------------------------------------ paged index (E2A-023)
class Rejecting(InMemoryTransactionalStore):
    writes = 0

    def put_if_version(self, *a, **k):
        self.writes += 1
        if self.writes > 500:
            raise AssertionError('append() does not stop')
        return CommitResult('CONFLICT')


def test_e2a_023_append_gives_up_with_a_typed_error(monkeypatch):
    monkeypatch.setattr('time.sleep', lambda seconds: None)
    store = Rejecting()
    with pytest.raises(ConcurrencyConflict, match='approvals'):
        PagedIndex(store, 'approvals', max_attempts=5).append('a')
    assert store.writes == 5
    with pytest.raises(ConcurrencyConflict):
        PagedIndex(Rejecting(), 'approvals').append('a')            # the default has a limit too


def test_e2a_023_append_stops_at_the_deadline():
    store = Rejecting()
    with pytest.raises(ConcurrencyConflict, match='deadline'):
        PagedIndex(store, 'approvals').append('a', deadline=Deadline.after(-1))
    assert store.writes == 0


# ------------------------------------------------------------------ tools (E2A-018, E2A-024)
class Slow(RestToolService):
    material = True

    def __init__(self): self.calls = 0
    async def _send_request(self, endpoint, body, **kwargs):
        self.calls += 1
        raise asyncio.TimeoutError()


FAST = {'retry_base_backoff': 0.001, 'retry_max_backoff': 0.002, 'retry_budget_cap': 100, 'tool_base_url': 'http://x'}


@pytest.mark.parametrize('honours, sent', [(False, 1), (True, 4)])
def test_e2a_024_a_material_tool_is_sent_again_only_if_its_target_knows_the_key(honours, sent):
    tool = Slow()
    if honours:
        tool.honours_idempotency_key = True
    ctx = RequestContext.begin(tenant_id='t', config=FAST, idempotency_key='k')
    result = ModifyAccess(ctx, FAST, {'post': tool}).call('post', {'amount': 1})
    assert tool.calls == sent and result['outcome'] == PhysicalOutcome.UNKNOWN
    if not honours:                                 # a caller's word does not replace the declaration
        asyncio.run(tool.execute({}, FAST, tenant_id='t', idempotency_key='k', safe_to_retry=True))
        assert tool.calls == 2


def test_e2a_024_a_read_is_still_retried():
    class Read(Slow):
        material = False
    tool = Read()
    ReadAccess(RequestContext.begin(tenant_id='t', config=FAST), FAST, {'get': tool}).call('get', {})
    assert tool.calls == 4


class Server(e2a.BaseMCPServer):
    server_name = 'ledger'


def mcp_server():
    class Echo(RestToolService):
        async def _send_request(self, endpoint, body, **kwargs): return {'physical_success': True, 'body': body}
    server = Server()
    server.wrap_api_as_tool(Echo(), 'echo', 'answers', {'type': 'object'})
    return server


def test_e2a_018_the_tool_list_has_the_shape_of_the_protocol():
    server = mcp_server()
    answer = server.serve({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})
    assert answer['result'] == {'tools': [{'name': 'echo', 'description': 'answers', 'inputSchema': {'type': 'object'}}]}
    assert answer['result']['tools'] == server.export_tool_manifest()['tools']
    assert asyncio.run(server.serve_async({'id': 2, 'method': 'tools/list'}))['result'] == answer['result']


def test_e2a_018_a_client_can_introduce_itself():
    server = mcp_server()
    hello = {'jsonrpc': '2.0', 'id': 0, 'method': 'initialize',
             'params': {'protocolVersion': '1900-01-01', 'capabilities': {}, 'clientInfo': {'name': 'c', 'version': '1'}}}
    result = server.serve(hello)['result']
    assert result == {'protocolVersion': '2025-06-18', 'capabilities': {'tools': {}},
                      'serverInfo': {'name': 'ledger', 'version': e2a.__version__}}
    assert server.serve(hello, {'mcp_protocol_version': '2025-11-25'})['result']['protocolVersion'] == '2025-11-25'
    assert server.serve({'jsonrpc': '2.0', 'method': 'notifications/initialized'}) == {}       # no answer to send
    assert server.serve({'jsonrpc': '2.0', 'id': 3, 'method': 'ping'}) == {'jsonrpc': '2.0', 'id': 3, 'result': {}}
    assert server.serve({'jsonrpc': '2.0', 'id': 4, 'method': 'other'})['error']['code'] == -32601


# ------------------------------------------------------------------ retrieval (E2A-022)
class Index(BaseVectorIndex):
    def __init__(self): self.vectors = []
    def upsert(self, *a): pass
    def delete(self, *a): pass
    def search(self, namespace, query_text, query_vector, top_k):
        self.vectors.append(query_vector)
        return [{'text': query_text}]


class Rag(BaseRAGPipeline):
    def _evaluate_answer(self, answer, config=None, **kwargs): return 1.0


def test_e2a_022_without_an_embedding_model_a_vector_search_fails_clearly():
    rag = Rag()
    rag.vector_index = index = Index()
    with pytest.raises(ValueError, match='embedding_model'):
        rag.retrieve('terms?', tenant_id='t')
    assert index.vectors == []


def test_e2a_022_a_keyword_index_searches_by_keyword_on_purpose():
    class Keyword(Index):
        keyword_search = True
    rag = Rag()
    rag.vector_index = index = Keyword()
    assert rag.retrieve('terms?', tenant_id='t') == [{'text': 'terms?'}] and index.vectors == [None]


def test_e2a_022_a_search_of_the_pipelines_own_sees_that_there_is_no_vector():
    class Own(Rag):
        def _search_index(self, query_text, query_vector, config=None, tenant_id=None, **kwargs):
            return [{'text': query_text, 'vector': query_vector}]
    assert Own().retrieve('q', tenant_id='t') == [{'text': 'q', 'vector': None}]


# ------------------------------------------------------------------ output masking (E2A-021)
@pytest.mark.parametrize('config, masked', [({}, False), ({'dlp_mask_email': True}, True),
                                            ({'dlp_mask_email': True, 'dlp_patterns_replace': True}, True)])
def test_e2a_021_email_addresses_are_masked_only_when_asked(config, masked):
    from e2a_simulated_llm import SimulatedLLMService
    text = 'Contact bob.o+x@mail.acme.co.uk or @team, a@b.'
    service = SimulatedLLMService(default_response=text, config=config)
    out = asyncio.run(service.process_inference([{'role': 'user', 'content': 'q'}], tenant_id='t'))
    assert out['text'] == (f'Contact {e2a.DLP_MARKER} or @team, a@b.' if masked else text)
    assert out['dlp_redactions'] == int(masked)


# ------------------------------------------------------------------ profiles (E2A-020)
def profile(**config):
    return e2a.bindings.Profile.from_dict({'name': 'p', 'provider': 'x', 'config': config})


def test_e2a_020_a_misspelled_setting_is_named_when_the_profile_is_loaded(caplog):
    from e2a.bindings import bindings_from_profile
    with caplog.at_level(logging.WARNING, 'e2a.bindings'):
        bound = bindings_from_profile(profile(max_token_bugdet=5, max_token_budget=7, io_own=1))
    assert [w for w in bound.warnings if 'max_token_bugdet' in w] == bound.warnings and len(bound.warnings) == 1
    assert caplog.text.count('max_token_bugdet') == 1
    bound.verify()
    assert len(bound.warnings) == 1 and caplog.text.count('max_token_bugdet') == 1


def test_e2a_020_a_registered_key_of_the_project_is_accepted():
    from e2a.bindings import bindings_from_profile
    early = bindings_from_profile(profile(e2a_020_limit=5))
    assert early.warnings
    try:
        register_config_key(ConfigKey('e2a_020_limit', None, 1, int, 'Test', 'test'))
        assert bindings_from_profile(profile(e2a_020_limit=5)).warnings == []
        early.verify()                              # registered after the profile was loaded
        assert early.warnings == []
    finally:
        E2A_CONFIG.pop('e2a_020_limit', None)


# ------------------------------------------------------------------ nested reservations (E2A-025)
def test_e2a_025_a_handler_can_reserve_its_own_calls():
    from pydantic import BaseModel, ConfigDict
    from e2a import (CapabilityReadTool, CapabilityRegistry, CapabilitySpec, Identity, ImplementationBinding)

    class Fields(BaseModel):
        model_config = ConfigDict(extra='forbid')
        n: int
    budget = TurnBudget()
    crowded = []

    async def handler(args, ctx):
        for page in range(args.n):
            with budget.reserve('tool', depth=1, cost_micros=1):
                try:
                    with budget.reserve('tool', depth=1, cost_micros=1):
                        crowded.append('two at once')
                except e2a.BudgetExceeded:
                    pass
        return {'n': args.n}

    def tool(**options):
        binding = ImplementationBinding('local.pages', 1, (1,), 'service', 'local', 'read', 0, handler,
                                        lambda *a: True, cost_micros=10)
        spec = CapabilitySpec('finance.pages', 1, 'pages', Fields, Fields, 'read', lambda *a: True, (binding,))
        return CapabilityReadTool(CapabilityRegistry([spec]), 'finance.pages', 1, identity=Identity('t', 'u', []),
                                  granted_implementations={'local.pages'}, budget=budget, **options)
    ctx = RequestContext.begin(tenant_id='t', config={})
    assert asyncio.run(tool().execute({'n': 2}, ctx=ctx))['status'] == 'EXHAUSTED'       # as before
    budget = TurnBudget()
    assert asyncio.run(tool(reserve_leaf=False).execute({'n': 2}, ctx=ctx))['status'] == 'COMPLETED'
    assert budget.used['tool_calls'] == 2 and budget.used['cost_micros'] == 12 and crowded == []
    deep = asyncio.run(tool(reserve_leaf=False, depth=99).execute({'n': 1}, ctx=ctx))
    assert deep['status'] == 'EXHAUSTED'                                                   # the depth still counts
