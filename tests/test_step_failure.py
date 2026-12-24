"""A failed step ends the workflow (E2A-001), and a committed effect is never released for a retry because
something else in the run failed (E2A-002), in BaseWorkflow and in the CQRS orchestrator."""
import pytest
from pydantic import BaseModel

import e2a_cqrs_base as cqrs
from e2a import ApprovalRequired, ApprovalStage, BaseAgent, BaseGovernanceFramework, BaseWorkflow, Step, Steps
from e2a.core import PhysicalOutcome
from e2a.tools import RestToolService
from e2a_inmemory_adapters import InMemoryCheckpointStore, InMemoryIdempotencyStore


class Ledger(RestToolService):
    material = True

    def __init__(self, *results):
        self.keys, self.results = [], list(results)

    async def _send_request(self, endpoint, body, **kwargs):
        self.keys.append(kwargs.get('idempotency_key'))
        return self.results.pop(0) if self.results else {'status': 'ok', 'physical_success': True}


class Quiet(BaseAgent):
    def _build_messages(self, state, ctx):
        return None


class Broken(Quiet):
    def _prepare(self, state, ctx, io_read):
        raise RuntimeError('ledger read failed')


class BrokenOnce(Quiet):
    runs = 0

    def _prepare(self, state, ctx, io_read):
        self.runs += 1
        if self.runs == 1:
            raise RuntimeError('ledger read failed')


class Post(Quiet):
    tool = 'post'

    def _act(self, state, ctx, io_modify):
        return [io_modify.call(self.tool, {'amount': 20})]


class PostFee(Post):
    tool = 'fee'


class NotifyFails(Quiet):
    def _act(self, state, ctx, io_modify):
        raise RuntimeError('mail server down')


class AgentLike:
    """Not a BaseAgent: it reports a failure through failed_keys only, as LLMOnlyAgent does."""
    def run(self, state, config=None, failed_keys=None, idempotency_key=None, correlation_id=None, **kwargs):
        failed_keys.append(idempotency_key or correlation_id)
        return state


def workflow(*steps):
    class WriteOff(BaseWorkflow):
        def _build_workflow(self, ctx):
            return Steps(*steps)

        def _generate_idempotency_key(self, state, ctx):
            return f"writeoff-{state['sid']}"

        def _handle_error(self, error, state, ctx):
            state['error'] = str(error)
    return WriteOff()


def setup(**tools):
    ledger = Ledger()
    return ledger, {'idempotency_store': InMemoryIdempotencyStore(), 'tools': {'post': ledger, **tools}}


def request(**extra):
    return {'tenant_id': 't1', 'sid': 'S1', **extra}


def statuses(state):
    return [(s['step'], s['status']) for s in state['steps']]


@pytest.mark.parametrize('agent', [Broken(), AgentLike()])
def test_e2a_001_a_failed_step_stops_the_workflow(agent):
    ledger, config = setup()
    state = workflow(Step('investigate', agent), Step('post', Post(), material=True)).execute(request(), config)
    assert ledger.keys == []
    assert statuses(state) == [('investigate', 'FAILED')] and state['steps'][-1]['stopped']
    assert state['failed_keys']


def test_a_failure_from_an_earlier_run_does_not_fail_the_next_one():
    ledger, config = setup()
    flow = workflow(Step('investigate', BrokenOnce()), Step('post', Post(), material=True))
    state = flow.execute(request(), config)
    assert state['failure'] and ledger.keys == []
    state['steps'] = []
    state = flow.execute(state, config)                      # the caller retries with the same state
    assert statuses(state) == [('investigate', 'DONE'), ('post', 'DONE')]
    assert 'failure' not in state and ledger.keys == ['writeoff-S1']


def test_e2a_002_a_committed_posting_is_never_repeated_when_a_later_step_fails():
    ledger, config = setup()
    flow = workflow(Step('post', Post(), material=True), Step('notify', NotifyFails()))
    first = flow.execute(request(), config)
    assert statuses(first) == [('post', 'DONE'), ('notify', 'FAILED')] and first['failed_keys']
    for _ in range(2):
        again = flow.execute(request(), config)
        assert again['status'] == 'REPLAYED' and again['outcome'] == 'COMMITTED'
    assert len(ledger.keys) == 1


def test_a_later_step_that_commits_nothing_does_not_hide_the_posting():
    fee = Ledger({'status': 500, 'physical_success': False}, {'status': 500, 'physical_success': False})
    ledger, config = setup(fee=fee)
    flow = workflow(Step('post', Post(), material=True), Step('fee', PostFee(), material=True),
                    Step('notify', NotifyFails()))
    first = flow.execute(request(), config)
    assert first['outcome'] == 'NOT_COMMITTED'               # what the last material step reported
    assert flow.execute(request(), config)['status'] == 'REPLAYED'
    assert len(ledger.keys) == 1


@pytest.mark.parametrize('given', [{'outcome': 'COMMITTED'}, {'response': {'outcome': 'COMMITTED'}}])
def test_a_failure_before_anything_was_committed_is_still_retried(given):
    ledger, config = setup()
    flow = workflow(Step('check', BrokenOnce(), material=True), Step('post', Post(), material=True))
    flow.execute(request(**given), config)       # the caller's own word is not evidence
    assert ledger.keys == []
    again = flow.execute(request(), config)
    assert again['outcome'] == 'COMMITTED' and ledger.keys == ['writeoff-S1']


def test_a_posting_before_an_approval_pause_still_counts_after_resume():
    class Approvals(BaseGovernanceFramework):
        stages = [ApprovalStage(required=lambda state, ctx: state.get('outcome') == 'COMMITTED')]
    ledger, config = setup()
    config.update(checkpoint_store=InMemoryCheckpointStore(), governance_engine=Approvals())
    flow = workflow(Step('post', Post(), material=True), Step('notify', NotifyFails()))
    paused = flow.execute(request(requested_by='asha'), config)
    assert statuses(paused) == [('post', 'DONE'), ('notify', 'PAUSED')]
    resumed = flow.resume(paused['checkpoint_id'], {'approved': True, 'decided_by': 'manager'}, config, tenant_id='t1')
    assert resumed['steps'][-1]['status'] == 'FAILED'
    del config['governance_engine']
    assert flow.execute(request(requested_by='asha'), config)['status'] == 'REPLAYED' and len(ledger.keys) == 1


class CommandIn(BaseModel):
    sid: str


class CommandOut(BaseModel):
    sid: str = ''
    outcome: str = ''


class Command(cqrs.BaseCommandService):
    input_dto_model, output_dto_model = CommandIn, CommandOut

    def __init__(self, commits, fails):
        self.commits, self.fails = commits, fails

    def _execute_business_logic(self, dto, config, **kwargs):
        if self.fails:
            raise RuntimeError('ledger read failed')
        return CommandOut(sid=dto.sid, outcome=PhysicalOutcome.COMMITTED.value)

    def _execute_outbox_commit(self, dto, config, **kwargs):
        self.commits.append(dto.sid)

    def _synchronize_cache(self, dto, config, **kwargs):
        pass


class Orchestrator(cqrs.BaseOrchestrator):
    """`dead_letter`: the commit gate dead-letters a follow-up of a command that goes through."""
    def __init__(self, fails=False, dead_letter=False):
        self.commits, self.fails, self.dead_letter = [], fails, dead_letter

    def _is_read_scenario(self, state, config):
        return False

    def _get_query_service(self, resource, config):
        raise NotImplementedError

    def _get_command_service(self, action, config):
        outer, command = self, Command(self.commits, self.fails)
        if outer.dead_letter:
            command._commit_gate = lambda key, failed_keys, config, **kw: failed_keys.append('notify') or True
        return command

    def _generate_idempotency_key(self, state, config, **kwargs):
        return state['sid']

    def _handle_error(self, error, state, config, **kwargs):
        state['error'] = repr(error)


def test_e2a_002_cqrs_a_committed_command_is_never_repeated_when_something_else_failed():
    config, orchestrator = {'idempotency_store': InMemoryIdempotencyStore()}, Orchestrator(dead_letter=True)
    first = orchestrator.execute(request(), config)
    assert first['failed_keys'] == ['notify'] and first['outcome'] == 'COMMITTED'
    assert orchestrator.execute(request(), config)['status'] == 'REPLAYED'
    assert orchestrator.commits == ['S1']


def test_cqrs_an_outcome_in_the_request_is_not_evidence_of_a_commit():
    config, orchestrator = {'idempotency_store': InMemoryIdempotencyStore()}, Orchestrator(fails=True)
    orchestrator.execute(request(outcome='COMMITTED'), config)
    orchestrator.fails = False
    assert orchestrator.execute(request(), config).get('status') != 'REPLAYED'
    assert orchestrator.commits == ['S1']


# --- E2A-026 (issue 106): the same step fails after it posted
class PostThenFails(Quiet):
    """Posts, then raises itself, for example while reading the answer."""
    error = RuntimeError('the answer has no document number')

    def _act(self, state, ctx, io_modify):
        for payload in state.get('postings', [{'amount': 20}]):
            io_modify.call('post', payload)
        raise self.error


class PostThenCannotConfirm(Post):
    def _confirm(self, state, ctx, io_read, outcomes):
        raise TimeoutError('read-back timed out')


class PostThenPauses(PostThenFails):
    error = ApprovalRequired('asks too late')


@pytest.mark.parametrize('agent', [PostThenFails(), PostThenCannotConfirm(), PostThenPauses()])
def test_e2a_026_a_posting_is_not_repeated_when_its_own_step_fails_after_it(agent):
    ledger, config = setup()
    config['checkpoint_store'] = InMemoryCheckpointStore()
    flow = workflow(Step('post', agent, material=True))
    first = flow.execute(request(), config)
    assert statuses(first) == [('post', 'FAILED')] and first['outcome'] == 'COMMITTED' and first['errors']
    for _ in range(2):
        again = flow.execute(request(), config)
        assert again['status'] == 'REPLAYED' and again['outcome'] == 'COMMITTED'
    assert ledger.keys == ['writeoff-S1']


@pytest.mark.parametrize('results, outcome, repeat, sent', [
    ([{'status': 'ERROR', 'physical_success': False, 'outcome': 'UNKNOWN'}], 'UNKNOWN', 'RECOVERY_REQUIRED', 1),
    # one of two went through: neither "done" nor "try again" is true, so a person or the reconciler decides
    ([{'physical_success': True}, {'physical_success': False}], 'UNKNOWN', 'RECOVERY_REQUIRED', 2),
    # nothing happened: the request may be sent again
    ([{'physical_success': False}, {'physical_success': False}], 'NOT_COMMITTED', None, 2),
])
def test_e2a_026_the_recorded_outcomes_decide_whether_the_key_is_released(results, outcome, repeat, sent):
    ledger, config = setup()
    ledger.results = list(results)
    flow = workflow(Step('post', PostThenFails(), material=True))
    postings = [{'amount': n + 1} for n in range(len(results))]
    assert flow.execute(request(postings=postings), config)['outcome'] == outcome
    assert flow.execute(request(postings=postings), config).get('status') == repeat
    assert len(ledger.keys) == (sent if repeat else sent * 2)


# --- E2A-027 (issue 107): the same request arrives while the workflow waits for an approval after a posting
class ReadsFacts(Quiet):
    def _act(self, state, ctx, io_modify):
        state['closed'] = True
        return []


class ApproveClosing(BaseGovernanceFramework):
    stages = [ApprovalStage(required=lambda state, ctx: state.get('outcome') is not None)]


def paused_after_posting():
    ledger, config = setup()
    config.update(checkpoint_store=InMemoryCheckpointStore(), governance_engine=ApproveClosing())
    flow = workflow(Step('post', Post(), material=True), Step('close', ReadsFacts()))
    state = flow.execute(request(requested_by='asha'), config)
    assert state['status'] == 'AWAITING_WEBHOOK' and ledger.keys == ['writeoff-S1']
    return ledger, config, flow, state


def test_e2a_027_a_repeat_during_the_pause_does_not_post_and_resume_still_finishes():
    ledger, config, flow, paused = paused_after_posting()
    for _ in range(2):
        repeat = flow.execute(request(requested_by='asha'), config)
        assert repeat['status'] == 'RECOVERY_REQUIRED' and 'checkpoint_id' not in repeat
    done = flow.resume(paused['checkpoint_id'], {'approved': True, 'decided_by': 'ravi'}, config, tenant_id='t1')
    assert done['closed'] and done['outcome'] == 'COMMITTED' and 'status' not in done
    assert flow.execute(request(requested_by='asha'), config)['status'] == 'REPLAYED'
    assert ledger.keys == ['writeoff-S1']


def test_e2a_027_a_rejection_after_a_posting_settles_the_key():
    ledger, config, flow, paused = paused_after_posting()
    refused = flow.resume(paused['checkpoint_id'], {'approved': False, 'decided_by': 'ravi'}, config, tenant_id='t1')
    assert refused['status'] == 'REJECTED' and 'closed' not in refused
    repeat = flow.execute(request(requested_by='asha'), config)
    assert repeat['status'] == 'REPLAYED' and repeat['outcome'] == 'COMMITTED'
    assert ledger.keys == ['writeoff-S1']


def test_a_pause_before_any_posting_still_frees_the_key():
    ledger, config = setup()

    class Controls(BaseGovernanceFramework):
        stages = [ApprovalStage(required=lambda state, ctx: True)]
    config.update(checkpoint_store=InMemoryCheckpointStore(), governance_engine=Controls())
    flow = workflow(Step('post', Post(), material=True))
    paused = flow.execute(request(requested_by='asha'), config)
    assert config['idempotency_store'].state_of('writeoff-S1', 't1') == 'FAILED_RETRYABLE'
    done = flow.resume(paused['checkpoint_id'], {'approved': True, 'decided_by': 'ravi'}, config, tenant_id='t1')
    assert done['outcome'] == 'COMMITTED' and ledger.keys == ['writeoff-S1']


def test_a_pause_after_an_unclear_posting_waits_for_reconciliation():
    ledger, config = setup()
    ledger.results = [{'status': 'ERROR', 'physical_success': False, 'outcome': 'UNKNOWN'}]
    config.update(checkpoint_store=InMemoryCheckpointStore(), governance_engine=ApproveClosing())
    flow = workflow(Step('post', Post(), material=True), Step('close', ReadsFacts()))
    paused = flow.execute(request(requested_by='asha'), config)
    assert flow.execute(request(requested_by='asha'), config)['status'] == 'RECOVERY_REQUIRED'
    done = flow.resume(paused['checkpoint_id'], {'approved': True, 'decided_by': 'ravi'}, config, tenant_id='t1')
    assert done['closed'] and done['outcome'] == 'UNKNOWN'
    assert flow.execute(request(requested_by='asha'), config)['status'] == 'RECOVERY_REQUIRED'
    assert ledger.keys == ['writeoff-S1']
