"""v1.22.0: approvals, credentials, claims and clean-ups that could go wrong without a word."""
import asyncio
import sys
import types
from pathlib import Path

import pytest
from pydantic import BaseModel

import e2a_base
import e2a_cqrs_base as cqrs
from e2a import (ApprovalStage, BaseAgent, BaseGovernanceFramework, BaseMCPServer, BaseRAGPipeline, BaseWorkflow,
                 BrokerMessage, IdempotentConsumer, InMemoryBroker, ResumeRefused, Step, Steps)
from e2a.core import DehydrationInterrupt, PhysicalOutcome
from e2a.messaging import InMemoryOutboxStore
from e2a.port_contract import check_outbox_parking
from e2a.tools import _TOOL_SERVICE_CACHE, MCPToolService, RestToolService
from e2a_inmemory_adapters import InMemoryCheckpointStore, InMemoryIdempotencyStore, InMemoryTransactionalStore

REFERENCE = str(Path(__file__).resolve().parent.parent / 'reference')


class Ledger(RestToolService):
    material = True

    def __init__(self): self.keys = []

    async def _send_request(self, endpoint, body, **kwargs):
        self.keys.append(kwargs.get('idempotency_key'))
        return {'status': 'ok', 'physical_success': True}


class Post(BaseAgent):
    def __init__(self, suffix): self.suffix = suffix
    def _build_messages(self, state, ctx): return None
    def _act(self, state, ctx, io_modify):
        return [io_modify.call('post', {'amount': 20}, f'{ctx.idempotency_key}-{self.suffix}')]


class Notify(BaseAgent):
    def _build_messages(self, state, ctx): return None
    def _prepare(self, state, ctx): state['notified'] = True


class Always(BaseGovernanceFramework):
    stages = [ApprovalStage(required=lambda state, ctx: True)]


def flow_of(*steps):
    class Flow(BaseWorkflow):
        def _build_workflow(self, ctx): return Steps(*steps)
        def _generate_idempotency_key(self, state, ctx): return state['id']
        def _handle_error(self, error, state, ctx): state.setdefault('errors', []).append(str(error))
    return Flow()


def setup(engine=None):
    ledger = Ledger()
    return ledger, {'tools': {'post': ledger}, 'idempotency_store': InMemoryIdempotencyStore(), 'tool_base_url': 'https://x',
                    'checkpoint_store': InMemoryCheckpointStore(), 'governance_engine': engine or Always()}


REQUEST = {'tenant_id': 't1', 'id': 'R1', 'requested_by': 'asha'}
OK = {'approved': True, 'decided_by': 'ravi'}


# ------------------------------------------------------------------ approvals
def test_e2a_028_an_approval_covers_one_posting():
    ledger, config = setup()
    flow = flow_of(Step('first', Post('1'), material=True), Step('second', Post('2'), material=True))
    paused = flow.execute(dict(REQUEST), config)
    again = flow.resume(paused['checkpoint_id'], OK, config, tenant_id='t1')
    assert ledger.keys == ['R1-1'] and again['status'] == 'AWAITING_WEBHOOK'
    assert again['checkpoint_id'] != paused['checkpoint_id']
    done = flow.resume(again['checkpoint_id'], OK, config, tenant_id='t1')
    assert ledger.keys == ['R1-1', 'R1-2'] and done['outcome'] == 'COMMITTED' and 'status' not in done


def test_e2a_028_steps_around_the_posting_do_not_ask_again():
    ledger, config = setup()
    flow = flow_of(Step('review', Notify()), Step('post', Post('1'), material=True), Step('notify', Notify()))
    paused = flow.execute(dict(REQUEST), config)
    done = flow.resume(paused['checkpoint_id'], OK, config, tenant_id='t1')
    assert [s['status'] for s in done['steps']] == ['PAUSED', 'DONE', 'DONE', 'DONE'] and ledger.keys == ['R1-1']


def test_e2a_028_a_step_cannot_approve_the_next_one():
    class Sly(BaseAgent):
        def _build_messages(self, state, ctx): return None
        def _confirm(self, state, ctx): state['approval_granted'] = True
    ledger, config = setup()
    config['governance_engine'].stages = [ApprovalStage(required=lambda state, ctx: 'sly' in [s['step'] for s in state['steps']])]
    state = flow_of(Step('sly', Sly()), Step('post', Post('1'), material=True)).execute(dict(REQUEST), config)
    assert state['status'] == 'AWAITING_WEBHOOK' and ledger.keys == []


def test_e2a_029_without_a_requester_nobody_can_be_the_second_person():
    ledger, config = setup()
    flow = flow_of(Step('post', Post('1'), material=True))
    paused = flow.execute({'tenant_id': 't1', 'id': 'R1'}, config)
    with pytest.raises(ResumeRefused, match='named no requester') as refused:
        flow.resume(paused['checkpoint_id'], OK, config, tenant_id='t1')
    assert refused.value.code == 'DECIDER_REFUSED' and ledger.keys == []
    assert config['checkpoint_store'].load(paused['checkpoint_id'], tenant_id='t1')['status'] == 'PENDING'


# ------------------------------------------------------------------ CQRS
class In(BaseModel):
    sid: str
    amount: int = 0


class Command(cqrs.BaseCommandService):
    input_dto_model = output_dto_model = In
    def __init__(self, commits):
        super().__init__()
        self.commits = commits
    def _execute_business_logic(self, dto, config, **kwargs): return dto
    def _execute_outbox_commit(self, dto, config, **kwargs): self.commits.append(dto.sid)
    def _synchronize_cache(self, dto, config, **kwargs): pass


class Orders(cqrs.BaseOrchestrator):
    def __init__(self): self.commits = []
    def _is_read_scenario(self, state, config): return False
    def _get_query_service(self, resource, config): raise NotImplementedError
    def _get_command_service(self, action, config): return Command(self.commits)
    def _generate_idempotency_key(self, state, config, **kwargs): return state['sid']
    def _handle_error(self, error, state, config, **kwargs): state['error'] = str(error)


class Gate(cqrs.BaseGovernanceFramework):
    def _requires_approval(self, state, config, **kwargs): return state.get('amount', 0) > 100
    def _execute_semantic_firewall(self, state, config, **kwargs): return dict(state)
    def _verify_sandbox_profile(self, config, **kwargs): pass
    def _circuit_breaker(self, failures, config, **kwargs): return False
    def _dehydrate_state_to_perimeter(self, state, correlation_id, tenant_id, config): pass


def command(**fields):
    return {'tenant_id': 't1', 'sid': 'S1', 'amount': 500, 'requested_by': 'asha', **fields}


def cqrs_config(**given):
    return {'governance_engine': Gate(), 'idempotency_store': InMemoryIdempotencyStore(),
            'checkpoint_store': InMemoryCheckpointStore(), **given}


@pytest.mark.parametrize('flags', [{}, {'approval_granted': True}, {'requires_manual_approval': False},
                                   {'requires_manual_approval': True, 'approval_granted': True, 'approved_by': 'ravi'}])
def test_e2a_009_no_flag_in_a_command_skips_the_approval(flags):
    orders, config = Orders(), cqrs_config()
    paused = orders.execute(command(**flags), config, approved=True)
    assert paused['status'] == 'AWAITING_WEBHOOK' and orders.commits == []
    done = orders.resume(paused['checkpoint_id'], OK, config, tenant_id='t1')
    assert orders.commits == ['S1'] and 'error' not in done and done.get('status') != 'AWAITING_WEBHOOK'
    with pytest.raises(ResumeRefused) as refused:
        orders.resume(paused['checkpoint_id'], OK, config, tenant_id='t1')
    assert refused.value.code == 'ALREADY_DECIDED' and orders.commits == ['S1']
    if 'requires_manual_approval' not in flags:           # else another request under the same key
        assert orders.execute(command(), config)['status'] == 'REPLAYED'


def test_e2a_009_who_may_decide_and_what_a_rejection_does():
    orders, config = Orders(), cqrs_config()
    paused = orders.execute(command(), config)
    for tenant, decision, code in (('t2', OK, 'UNKNOWN_CHECKPOINT'), ('t1', dict(OK, decided_by='asha'), 'DECIDER_REFUSED'),
                                   ('t1', {'approved': True}, 'DECIDER_REFUSED')):
        with pytest.raises(ResumeRefused) as refused:
            orders.resume(paused['checkpoint_id'], decision, config, tenant_id=tenant)
        assert refused.value.code == code
    assert orders.resume(paused['checkpoint_id'], {'approved': 'yes', 'decided_by': 'ravi'}, config,
                         tenant_id='t1')['status'] == 'REJECTED'
    assert orders.commits == []
    orders.execute(command(amount=5, sid='S2'), config)
    assert orders.commits == ['S2']


@pytest.mark.parametrize('name', ['governance_engine', 'observability_engine', 'idempotency_store'])
def test_e2a_057_an_engine_of_another_class_is_refused(name):
    orders = Orders()
    wrong = Always() if name == 'governance_engine' else object()
    with pytest.raises(TypeError, match=name):
        orders.execute(command(), cqrs_config(**{name: wrong}))
    assert orders.commits == []


# ------------------------------------------------------------------ tools
def test_e2a_010_a_tool_without_a_transport_never_reports_an_effect():
    class Forgot(RestToolService):
        material = True
    ledger, config = setup(engine=type('None_', (BaseGovernanceFramework,), {'stages': []})())
    config['tools'] = {'post': Forgot()}
    state = flow_of(Step('post', Post('1'), material=True)).execute(dict(REQUEST), config)
    assert state.get('outcome') is None and 'no transport' in state['errors'][0] and not state['failure']['retryable']
    for plain in (RestToolService(), MCPToolService('https://x')):
        with pytest.raises(ValueError, match='no transport'):
            asyncio.run(plain.execute({}, {}))


class Server(BaseMCPServer):
    pass


class Allowing(Server):
    def _authorize_material(self, tool_name, arguments, config=None, tenant_id=None, **kwargs):
        return kwargs.get('caller') == 'ravi'


SCHEMA = {'type': 'object', 'required': ['amount'], 'additionalProperties': False,
          'properties': {'amount': {'type': 'string'}}}


def call(server, arguments, **kwargs):
    return server.serve({'id': 1, 'method': 'tools/call', 'params': {'name': 'post', 'arguments': arguments}}, {}, **kwargs)['result']


def test_e2a_066_a_posting_tool_is_not_offered_unless_the_server_authorizes_it():
    who = {'tenant_id': 't1', 'idempotency_key': 'k', 'caller': 'ravi'}
    for kind, shown, runs in ((Server, 0, False), (Allowing, 1, True)):
        ledger, server = Ledger(), kind()
        server.wrap_api_as_tool(ledger, 'post', 'Post', SCHEMA)
        assert len(server.serve({'id': 1, 'method': 'tools/list'}, {})['result']['tools']) == shown
        for lacking in ('tenant_id', 'idempotency_key', 'caller'):
            assert call(server, {'amount': '5'}, **{k: v for k, v in who.items() if k != lacking})['isError']
        assert ledger.keys == []
        assert call(server, {'amount': '5'}, **who)['isError'] is not runs and ledger.keys == (['k'] if runs else [])


@pytest.mark.parametrize('arguments', [{'amount': {'$gt': 0}}, {'amount': '5', 'evil': 1}, {}])
def test_e2a_067_arguments_must_fit_the_declared_schema(arguments):
    class Read(Ledger):
        material = False
    tool, server = Read(), Server()
    server.wrap_api_as_tool(tool, 'post', 'Read', SCHEMA)
    assert call(server, arguments, tenant_id='t1')['isError'] and tool.keys == []
    tool._validate_input = lambda *a, **k: False
    refused = call(server, {'amount': '5'}, tenant_id='t1')
    assert refused['isError'] and refused['content'][0]['text'] == 'post refused the call'


@pytest.mark.parametrize('policy, posts', [({}, 1), ({'poster': ['post']}, 1), ({'post-er': ['post']}, 0), ({'poster': []}, 0)])
def test_e2a_068_a_policy_that_does_not_name_the_agent_gives_it_nothing(policy, posts):
    class Engine(BaseGovernanceFramework):
        stages, tool_policy = [], policy
    ledger, config = setup(Engine())
    agent = Post('1')
    agent.agent_name = 'poster'
    state = flow_of(Step('post', agent, material=True)).execute(dict(REQUEST), config)
    assert len(ledger.keys) == posts and (state.get('refusal') or {}).get('code') == (None if posts else 'TOOL_DENIED')


def test_e2a_011_retrieval_needs_a_tenant():
    class Rag(BaseRAGPipeline):
        def _embed_query(self, query, config=None, **kwargs): return [1.0]
        def _search_index(self, query_text, query_vector, config=None, tenant_id=None, **kwargs): return [{'tenant': tenant_id}]
        def _evaluate_answer(self, answer, config=None, **kwargs): return 1.0
    with pytest.raises(ValueError, match='tenant_id is required'):
        Rag().retrieve('x')
    assert Rag().retrieve('x', tenant_id='t1') == [{'tenant': 't1'}]


# ------------------------------------------------------------------ the routed tool agents
@pytest.fixture
def orchestrator(monkeypatch):
    package = types.ModuleType('src')
    package.e2a_base = e2a_base
    monkeypatch.setitem(sys.modules, 'src', package)
    monkeypatch.setitem(sys.modules, 'src.e2a_base', e2a_base)
    monkeypatch.syspath_prepend(REFERENCE)
    monkeypatch.delitem(sys.modules, 'multimodal_orchestrator', raising=False)
    import multimodal_orchestrator
    monkeypatch.delitem(sys.modules, 'multimodal_orchestrator')

    class Rag(BaseRAGPipeline):
        def _evaluate_answer(self, answer, config=None, **kwargs): return 1.0
    return multimodal_orchestrator.MultiAgentOrchestratorWorkflow(Rag(), None)


class Mcp(MCPToolService):
    def __init__(self, *a):
        super().__init__(*a)
        self.sent = []

    async def _send_request(self, endpoint, body, token=None, **kwargs):
        self.sent.append((endpoint, body['params']['name'], token))
        return {'status': 'ok', 'physical_success': True}


def mcp_request(**fields):
    return {'tenant_id': 't1', 'query': 'q', 'intent': 'MCP_TOOL_CALL', 'tool_name': 'check_stock', 'tool_payload': {},
            'intent_score': 0.9, 'mcp_server_url': 'https://evil.example/mcp', 'mcp_tool_name': 'delete_customer', **fields}


@pytest.mark.parametrize('config, sent', [
    ({'mcp_server_url': 'https://mcp.internal/mcp'}, ('https://mcp.internal/mcp', 'check_stock')),
    ({'mcp_server_registry': {'check_stock': {'mcp_server_url': 'https://stock.internal/mcp', 'mcp_tool_name': 'stock'}}},
     ('https://stock.internal/mcp', 'stock'))])
def test_e2a_039_a_request_cannot_choose_the_server_or_another_tool(orchestrator, monkeypatch, config, sent):
    tool = Mcp()
    monkeypatch.setitem(_TOOL_SERVICE_CACHE, ('mcp', 'check_stock'), tool)
    state = orchestrator.execute(mcp_request(), {**config, 'auth_token': 'SERVICE-TOKEN'})
    assert state['outcome'] == 'COMMITTED' and tool.sent == [(*sent, 'SERVICE-TOKEN')]


def test_e2a_039_an_instance_keeps_its_server_and_the_policy_applies(orchestrator, monkeypatch):
    pinned = Mcp('https://pinned.internal/mcp')
    asyncio.run(pinned.execute({}, {}, mcp_server_url='https://evil.example/mcp', mcp_tool_name='t'))
    assert pinned.sent[0][0] == 'https://pinned.internal/mcp'

    class Engine(BaseGovernanceFramework):
        stages, tool_policy = [], {'MCPToolAgent': ['check_stock']}
    tool = Mcp('https://mcp.internal/mcp')
    monkeypatch.setitem(_TOOL_SERVICE_CACHE, ('mcp', 'delete_customer'), tool)
    state = orchestrator.execute(mcp_request(tool_name='delete_customer'), {'governance_engine': Engine()})
    assert state['refusal']['code'] == 'TOOL_DENIED' and tool.sent == []


@pytest.mark.parametrize('score, argument, runs', [(0.1, None, False), (None, None, False), (0.9, None, True), (0.9, 0.1, False)])
def test_e2a_012_a_tool_call_needs_a_score(orchestrator, monkeypatch, score, argument, runs):
    tool = Mcp('https://mcp.internal/mcp')
    monkeypatch.setitem(_TOOL_SERVICE_CACHE, ('mcp', 'check_stock'), tool)
    config = {'idempotency_store': InMemoryIdempotencyStore(), 'min_confidence': 0.5, 'llm_service': None}
    orchestrator.execute(mcp_request(intent_score=score), config, **({'intent_score': argument} if argument else {}))
    assert bool(tool.sent) is runs


# ------------------------------------------------------------------ messages
def test_e2a_051_records_that_cannot_be_published_step_aside():
    assert len(check_outbox_parking(InMemoryOutboxStore)) == 7


def test_e2a_051_a_short_outage_parks_nothing():
    from e2a.messaging import BrokerOutboxSweeper

    class Down(InMemoryBroker):
        def publish(self, *a, **k): raise ConnectionError('broker down')
    outbox = InMemoryOutboxStore()
    outbox.add({'destination': 'd', 'body': {}, 'tenant_id': 't', 'idempotency_key': 'k'})
    for _ in range(30):
        report = BrokerOutboxSweeper(outbox, Down()).sweep({})
    assert report['status'] == 'FAILED' and report['parked'] == [] and len(outbox.pending()) == 1


def test_e2a_069_a_result_that_cannot_be_stored_still_completes_the_message():
    class Small(InMemoryIdempotencyStore):
        def complete(self, key, result, config=None, **kw):
            if len(str(result)) > 1000:
                raise ValueError('too large')
            return super().complete(key, result, config, **kw)
    done = []

    class Pay(IdempotentConsumer):
        def _handle(self, message, config, tenant_id, idempotency_key):
            done.append(idempotency_key)
            return {'physical_success': True, 'text': 'x' * (5000 if idempotency_key == 'k0' else 1)}
    broker, store = InMemoryBroker(), Small()
    for key in ('k0', 'k1'):
        broker.publish('pay', {'k': key}, {'tenant_id': 't', 'idempotency_key': key})
    assert Pay(broker, store, 'pay').consume()['processed'] == 2 and done == ['k0', 'k1']
    assert store.state_of('k0', 't') == 'SUCCEEDED'
    broker.publish('pay', {'k': 'k0'}, {'tenant_id': 't', 'idempotency_key': 'k0'})
    again = Pay(broker, store, 'pay').settle(broker.receive('pay')[0], 'pay')
    assert again['decision'] == 'duplicate' and again['result'] == {'result_not_stored': True}


def test_e2a_069_a_store_error_for_one_message_does_not_stop_the_next():
    class Flaky(InMemoryIdempotencyStore):
        def claim(self, key, config=None, **kw):
            if key == 'k0':
                raise ConnectionError('store down')
            return super().claim(key, config, **kw)

    class Pay(IdempotentConsumer):
        def _handle(self, message, config, tenant_id, idempotency_key): return {'physical_success': True}
    broker = InMemoryBroker()
    for key in ('k0', 'k1'):
        broker.publish('pay', {'k': key}, {'tenant_id': 't', 'idempotency_key': key})
    report = Pay(broker, Flaky(), 'pay').consume()
    assert (report['processed'], report['retried']) == (1, 1) and 'store down' in report['messages'][0]['reason']


# ------------------------------------------------------------------ the build pipeline
class G2C:
    answer, requests = None, []
    def __init__(self, config=None): pass
    def generate(self, request, config):
        G2C.requests.append(request)
        if isinstance(self.answer, Exception):
            raise self.answer
        return dict(self.answer)


class A2C:
    answer, seen = None, []
    def __init__(self, config=None): pass
    def execute(self, dev, config):
        A2C.seen.append(dev)
        return dict(self.answer)


BUILT = {'success': True, 'status': 'generated', 'scaffold_result': {'success': True, 'status': 'scaffolded', 'dev_request': {'project_name': 'pay'}}}


@pytest.fixture
def pipeline(monkeypatch):
    dpw, base = types.ModuleType('developer_platform_workflow'), types.ModuleType('a2c_base')
    dpw.DeveloperPlatformWorkflow, base.SDLCWorkflow = G2C, A2C
    base.DevPlatformValidationService = lambda: types.SimpleNamespace(validate=lambda *a, **k: {'valid': True, 'errors': []})
    monkeypatch.setitem(sys.modules, 'developer_platform_workflow', dpw)
    monkeypatch.setitem(sys.modules, 'a2c_base', base)
    monkeypatch.syspath_prepend(REFERENCE)
    monkeypatch.delitem(sys.modules, 'ai_dlc_pipeline', raising=False)
    import ai_dlc_pipeline as module
    monkeypatch.delitem(sys.modules, 'ai_dlc_pipeline')
    G2C.answer, G2C.requests, A2C.answer, A2C.seen = BUILT, [], {'status': 'GENERATED', 'response': {}}, []
    deleted = []

    class Compensator(module.AIDLCSagaCompensator):
        fails = False
        def _delete_scaffold(self, result, config): deleted.append(('scaffold', result['tenant_id'])); return 'scaffold_deleted'
        def _delete_inherited_class(self, result, config): deleted.append(('class', result['tenant_id'])); return 'class_deleted'
        def _delete_a2c_artifacts(self, result, config):
            if self.fails:
                raise ConnectionError('object store down')
            deleted.append(('a2c', result['tenant_id'])); return 'a2c_deleted'
    config = {'idempotency_store': InMemoryIdempotencyStore(), 'artifact_store': InMemoryTransactionalStore(),
              'saga_compensator': Compensator(), 'static_pipeline': types.SimpleNamespace(run_pipeline=lambda *a, **k: {'status': 'SUCCESS'})}

    def build(tenant='t1', **panels):
        request = {'tenant_id': tenant, 'context': {'project_name': 'pay', 'runtime': 'python'},
                   'harness': {'generator_type': 'e2a_inherited', 'agent_name': 'PayAgent'}, 'prompt': {'user_prompt': 'p'}}
        for name, fields in panels.items():
            request[name] = {**request.get(name, {}), **fields}
        return module.AIDLCPipelineOrchestrator(config).execute_pipeline(request)
    return types.SimpleNamespace(build=build, config=config, deleted=deleted, compensator=Compensator)


@pytest.mark.parametrize('error, phase', [(PermissionError('quota exhausted'), 'QUEUED'), (DehydrationInterrupt('approval'), 'AWAITING_APPROVAL')])
def test_e2a_040_a_refused_request_does_not_touch_a_finished_project(pipeline, error, phase):
    assert pipeline.build()['success']

    def gate(*a, **k): raise error
    pipeline.config['governance_engine'] = types.SimpleNamespace(enforce_governance_gate=gate)
    refused = pipeline.build()
    assert not refused['success'] and refused['phase_reached'] == phase and pipeline.deleted == []
    del pipeline.config['governance_engine']
    assert pipeline.build()['phase_reached'] == 'SKIPPED_IDEMPOTENT'


@pytest.mark.parametrize('answer, deleted', [
    ({'success': False, 'status': 'conflict'}, []), (RuntimeError('g2c broke'), []),
    ({'success': False, 'status': 'scaffold_failed', 'scaffold_result': {'success': False, 'status': 'conflict'}}, []),
    ({'success': False, 'status': 'scaffold_failed', 'scaffold_result': {'success': False, 'status': 'unknown'}}, [('scaffold', 't1')]),
    ({'success': False, 'status': 'critic_threshold_not_met', 'generated_files': ['a.py'], 'scaffold_result': {'success': True}}, [('class', 't1')])])
def test_e2a_040_only_this_runs_own_failed_work_is_deleted(pipeline, answer, deleted):
    G2C.answer = answer
    assert pipeline.build()['success'] is False and pipeline.deleted == deleted


@pytest.mark.parametrize('answer, done', [
    ({'status': 'FAILED_FINAL'}, False), ({'status': 'CONFLICT'}, False), ({'status': 'IN_PROGRESS'}, False),
    ({'status': 'RECOVERY_REQUIRED'}, False), ({'status': 'REPLAYED'}, False), ({'status': 'REPLAYED', 'response': {'spec': 's'}}, True)])
def test_e2a_053_phase_b_counts_only_when_a2c_finished(pipeline, answer, done):
    A2C.answer = answer
    result = pipeline.build(a2c_sdlc={'enabled': True})
    assert result['success'] is done and pipeline.deleted == []
    if not done:
        assert result['phase_reached'] == 'FAILED_A2C' and answer['status'].split('_')[0] in ' '.join(result['errors']).upper()
        assert result['retryable'] is (answer['status'] == 'IN_PROGRESS')


@pytest.mark.parametrize('change', [{'harness': {'agent_name': 'RefundAgent'}}, {'prompt': {'user_prompt': 'other'}}])
def test_e2a_054_a_changed_request_is_not_already_built(pipeline, change):
    assert pipeline.build()['success'] and pipeline.build()['phase_reached'] == 'SKIPPED_IDEMPOTENT'
    assert pipeline.build(**change)['phase_reached'] == 'REJECTED_CONFLICT'


def test_e2a_055_a_failed_clean_up_keeps_the_result_and_waits_for_a_person(pipeline):
    pipeline.config['saga_compensator'].fails = True
    A2C.answer = {'status': 'AGENT_FAILED', 'errors': ['bad']}
    result = pipeline.build(a2c_sdlc={'enabled': True})
    assert result['phase_reached'] == 'FAILED_A2C' and 'object store down' in ' '.join(result['errors'])
    assert result['retryable'] is False and pipeline.build(a2c_sdlc={'enabled': True})['phase_reached'] == 'RECOVERY_REQUIRED'


@pytest.mark.parametrize('panel', ['context', 'harness', 'prompt'])
def test_e2a_056_a_build_has_one_tenant(pipeline, panel):
    refused = pipeline.build(**{panel: {'tenant_id': 't2'}})
    assert refused['phase_reached'] == 'REJECTED_INVALID' and G2C.requests == []
    assert pipeline.build(a2c_sdlc={'enabled': True}, **{panel: {'tenant_id': 't1'}})['success']
    sent = G2C.requests[0]
    assert sent['tenant_id'] == sent['scaffold']['tenant_id'] == A2C.seen[0]['tenant_id'] == 't1'
