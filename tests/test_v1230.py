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


# ------------------------------------------------------------------ release gate (E2A-015)
def gate(tmp_path, golden=None, redteam=None, **config):
    from e2a.release import ProjectReleaseGate, gate_report

    class Gate(ProjectReleaseGate):
        deployed = False
        def _score_case(self, case): return 1.0
        def _probe(self, case): return []
        def _execute_deployment_rollout(self, strategy, config, **kwargs):
            self.deployed = True
            return {}
    (tmp_path / 'evals').mkdir()
    for name, cases in (('golden', golden), ('redteam', redteam)):
        if cases:
            (tmp_path / 'evals' / f'{name}.json').write_text(json.dumps(cases))
    made = Gate(tmp_path, run_tests=False)
    return made, gate_report(made, made.run_pipeline({'fleet_replica_count': 1, **config}))


CASES = [{'input': 'a'}]


@pytest.mark.parametrize('golden, redteam, missing', [
    (None, None, ['golden', 'redteam']), (CASES, None, ['redteam']), (None, CASES, ['golden'])])
def test_e2a_015_a_gate_without_its_sets_is_incomplete(tmp_path, golden, redteam, missing):
    made, report = gate(tmp_path, golden, redteam)
    assert report['status'] == 'INCOMPLETE' and not made.deployed
    assert all(f'evals/{name}.json' in report['error'] for name in missing)
    assert 'release_gate_allow_missing_evals' in report['error']
    assert report['rag_eval_score'] == (1.0 if golden else None)
    assert report['stages']['ragas_gate'] == ('PASSED' if golden else 'NOT_CONFIGURED: no evals/golden.json')


def test_e2a_015_a_new_project_can_opt_out_and_a_complete_one_passes(tmp_path):
    (tmp_path / 'a').mkdir(), (tmp_path / 'b').mkdir()
    made, report = gate(tmp_path / 'a', release_gate_allow_missing_evals=True)
    assert report['status'] == 'SUCCESS' and made.deployed and report['rag_eval_score'] is None
    assert report['stages']['dynamic_security'].startswith('NOT_CONFIGURED')
    assert gate(tmp_path / 'b', CASES, CASES)[1]['status'] == 'SUCCESS'


def test_e2a_015_a_hook_that_returns_nothing_is_not_an_opt_out(tmp_path):
    from e2a.release import ProjectReleaseGate

    class Forgot(ProjectReleaseGate):
        def _run_dynamic_security_checks(self, config, **kwargs): pass
    report = Forgot(tmp_path, run_tests=False).run_pipeline({'fleet_replica_count': 1, 'release_gate_allow_missing_evals': True})
    assert report['status'] == 'FAILED'


def test_e2a_015_the_command_line_exits_non_zero_until_it_is_told(tmp_path, capsys):
    from e2a.release import run_release_gate
    args = ['--root', str(tmp_path), '--skip-tests', '--report', str(tmp_path / 'r.json')]
    assert run_release_gate(args) == 1 and 'INCOMPLETE' in capsys.readouterr().out
    assert run_release_gate(args + ['--allow-missing-evals']) == 0


# ------------------------------------------------------------------ the build pipeline (E2A-016, 017, 062)
class G2C:
    answer = None
    def __init__(self, config=None): pass
    def generate(self, request, config):
        G2C.built += 1
        return dict(self.answer)


@pytest.fixture
def aidlc(monkeypatch):
    dpw, base = types.ModuleType('developer_platform_workflow'), types.ModuleType('a2c_base')
    dpw.DeveloperPlatformWorkflow, base.SDLCWorkflow, base.DevPlatformValidationService = G2C, object, object
    monkeypatch.setitem(sys.modules, 'developer_platform_workflow', dpw)
    monkeypatch.setitem(sys.modules, 'a2c_base', base)
    monkeypatch.syspath_prepend(REFERENCE)
    monkeypatch.delitem(sys.modules, 'ai_dlc_pipeline', raising=False)
    import ai_dlc_pipeline as module
    monkeypatch.delitem(sys.modules, 'ai_dlc_pipeline')
    G2C.answer, G2C.built = {'success': True, 'status': 'generated'}, 0

    def build(**config):
        return module.AIDLCPipelineOrchestrator(config).execute_pipeline(
            {'tenant_id': 't', 'context': {'project_name': 'pay', 'runtime': 'python'}}, config)
    return types.SimpleNamespace(module=module, build=build)


def test_e2a_016_no_build_without_a_real_static_pipeline(aidlc):
    class Half(aidlc.module.AIDLCStaticPipeline):
        def _execute_test_suite(self, config, **kwargs): return True
    for static in (None, aidlc.module.AIDLCStaticPipeline(), Half()):
        store = InMemoryIdempotencyStore()
        refused = aidlc.build(static_pipeline=static, idempotency_store=store)
        assert refused['phase_reached'] == 'REJECTED_INVALID' and refused['retryable'] is False and G2C.built == 0
        assert 'static_pipeline' in refused['errors'][0] and store.state_of('aidlc:pay:python:?:?', 't') is None
    assert '_run_static_security_scans' in refused['errors'][0] and '_execute_test_suite' not in refused['errors'][0]


@pytest.mark.parametrize('failing', [None, '_run_static_security_scans', '_execute_test_suite', '_verify_scaffold_contracts'])
def test_e2a_016_a_failing_check_cannot_reach_verified(aidlc, failing):
    checks = {name: (lambda self, config, _ok=name != failing, **kwargs: _ok) for name in
              ('_run_static_security_scans', '_execute_test_suite', '_verify_scaffold_contracts')}
    result = aidlc.build(static_pipeline=type('Static', (aidlc.module.AIDLCStaticPipeline,), checks)(), fleet_replica_count=1)
    assert (result['phase_reached'] == 'E2A_VERIFIED') is result['success'] is (failing is None)


def test_e2a_016_the_placeholder_itself_never_passes(aidlc):
    report = aidlc.module.AIDLCStaticPipeline().run_pipeline({'fleet_replica_count': 1})
    assert report['status'] == 'FAILED' and '_run_static_security_scans' in report['error']


@pytest.mark.parametrize('phase', ['FAILED_G2C_P0', 'FAILED_A2C', 'A2C_DONE'])
def test_e2a_017_the_default_clean_up_reports_only_what_it_did(aidlc, phase):
    store = InMemoryTransactionalStore()
    store.put('artifact:base.py', {'refs': ['me'], 'created_by': 'me', 'deleted': False})
    result = {'phase_reached': phase, 'generator_result': {
        'status': 'failed', 'generated_files': ['a.py'], 'scaffold_result': {'success': False, 'status': 'failed'},
        'generator_key': 'me', 'abstract_class_path': 'base.py'}}
    config = {'artifact_store': store, 'compensation_delete_orphan_abstract': True}
    actions = aidlc.module.AIDLCSagaCompensator().compensate(result, config)['actions']
    assert actions[-1] == 'abstract_class_delete_not_implemented' and len(actions) > 1
    assert all(a.endswith('_not_implemented') for a in actions)
    assert store.get('artifact:base.py') == {'refs': [], 'created_by': 'me', 'deleted': False}     # it is still there


@pytest.mark.parametrize('status, again', [('critic_threshold_not_met', False), ('failed_final', False), ('conflict', False),
                                           ('recovery_required', False), ('in_progress', True), ('error', True)])
@pytest.mark.parametrize('where', ['generator', 'scaffold'])
def test_e2a_062_a_build_that_can_never_pass_is_not_sent_again(aidlc, status, again, where, caplog):
    G2C.answer = {'success': False, 'status': status} if where == 'generator' else \
        {'success': False, 'status': 'scaffold_failed', 'scaffold_result': {'success': False, 'status': status}}
    store = InMemoryIdempotencyStore()
    static = types.SimpleNamespace(run_pipeline=lambda *a, **k: {'status': 'SUCCESS'})
    result = aidlc.build(static_pipeline=static, idempotency_store=store, dlq_queue_url='q')
    assert result['phase_reached'] == 'FAILED_G2C_P0' and result['retryable'] is again
    assert f'(retryable={again})' in caplog.text
    assert store.state_of('aidlc:pay:python:?:?', 't') == 'FAILED_RETRYABLE'        # a corrected request can build


# ------------------------------------------------------------------ one approval task per request (E2A-013)
def approval_flow(early):
    """A workflow that pauses before its claim (early) or at its posting step, and posts once."""
    from test_v1220 import Ledger, Post
    from e2a import ApprovalStage, BaseAgent

    class Gate(BaseGovernanceFramework):
        stages = [ApprovalStage(required=lambda state, ctx: state['at'] == ('check' if early else 'post'))]

    class Check(BaseAgent):
        def _build_messages(self, state, ctx): return None
        def _prepare(self, state, ctx): state['at'], state['read_at'] = 'check', object()     # differs for each run

    class PostIt(Post):
        def _prepare(self, state, ctx): state['at'] = 'post'

    class Flow(BaseWorkflow):
        def _build_workflow(self, ctx): return Steps(Step('check', Check()), Step('post', PostIt('1'), material=True))
        def _generate_idempotency_key(self, state, ctx): return f"order-{state['order']}"
        def _handle_error(self, error, state, ctx): state['err'] = repr(error)
    store, ledger = InMemoryCheckpointStore(), Ledger()
    return Flow(), store, {'checkpoint_store': store, 'idempotency_store': InMemoryIdempotencyStore(), 'tools': {'post': ledger},
                           'governance_engine': Gate(), 'tool_base_url': 'https://x'}


YES, NO = {'approved': True, 'decided_by': 'boss'}, {'approved': False, 'decided_by': 'boss'}


def order(**fields):
    return {'tenant_id': 't', 'order': 1, 'requested_by': 'ann', **fields}


@pytest.mark.parametrize('early', [True, False])
def test_e2a_013_a_repeated_request_keeps_its_one_approval_task(early):
    flow, store, config = approval_flow(early)
    first, second = flow.execute(order(), config), flow.execute(order(correlation_id='other'), config)
    assert first['status'] == second['status'] == 'AWAITING_WEBHOOK', first.get('err')
    assert first['checkpoint_id'] == second['checkpoint_id'] and len(store._items) == 1
    flow.resume(first['checkpoint_id'], YES, config, tenant_id='t')
    assert config['tools']['post'].keys == ['order-1-1']
    with pytest.raises(ResumeRefused):
        flow.resume(second['checkpoint_id'], YES, config, tenant_id='t')


@pytest.mark.parametrize('early', [True, False])
def test_e2a_013_requests_that_arrive_together_share_one_task(early):
    flow, store, config = approval_flow(early)
    barrier, out = threading.Barrier(8), []

    def send():
        barrier.wait(5)
        out.append(flow.execute(order(), config))
    threads = [threading.Thread(target=send) for _ in range(8)]
    [t.start() for t in threads], [t.join(20) for t in threads]
    paused = {r['checkpoint_id'] for r in out if r['status'] == 'AWAITING_WEBHOOK'}
    assert len(out) == 8 and len(paused) == 1 and len(store._items) == 1
    assert {r['status'] for r in out} <= {'AWAITING_WEBHOOK', 'IN_PROGRESS'}


def test_e2a_013_another_request_or_a_new_try_gets_a_task_of_its_own():
    flow, store, config = approval_flow(early=True)
    first = flow.execute(order(), config)['checkpoint_id']
    others = [flow.execute(order(**change), config)['checkpoint_id'] for change in (
        {'order': 2}, {'amount': 5}, {'tenant_id': 'u'}, {'requested_by': 'bob'}, {'idempotency_key': 'k'})]
    assert len({first, *others}) == 6
    flow.resume(first, NO, config, tenant_id='t')                       # rejected: sending it again asks again
    again = flow.execute(order(), config)['checkpoint_id']
    assert again != first and flow.execute(order(), config)['checkpoint_id'] == again


def test_e2a_013_a_store_without_create_if_absent_works_as_before():
    class Old(InMemoryCheckpointStore):
        save_if_absent = False
        def save(self, checkpoint, config=None, **kw): self._items[checkpoint['checkpoint_id']] = dict(checkpoint)
    flow, _, config = approval_flow(early=True)
    config['checkpoint_store'] = Old()
    assert flow.execute(order(), config)['checkpoint_id'] != flow.execute(order(), config)['checkpoint_id']


def test_e2a_013_the_port_contract():
    from e2a.port_contract import check_checkpoint_repeat
    assert len(check_checkpoint_repeat(lambda clock: InMemoryCheckpointStore())) == 5


def test_e2a_013_a_repeated_command_keeps_its_one_approval_task():
    from test_v1220 import Orders, command, cqrs_config
    config, orders = cqrs_config(), Orders()
    first, second, bob = (orders.execute(command(requested_by=who), config) for who in ('asha', 'asha', 'bob'))
    assert first['status'] == second['status'] == 'AWAITING_WEBHOOK' and first['checkpoint_id'] == second['checkpoint_id']
    assert bob['checkpoint_id'] != first['checkpoint_id'] and len(config['checkpoint_store']._items) == 2
    orders.resume(first['checkpoint_id'], YES, config, tenant_id='t1')
    assert orders.commits == ['S1'] and orders.execute(command(), config)['status'] == 'REPLAYED'
