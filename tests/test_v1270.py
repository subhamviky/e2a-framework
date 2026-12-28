"""v1.27.0: chat turns that run once, the history window, and approvals that end."""
import json

import pytest

from e2a import (ApprovalStage, BaseAgent, BaseGovernanceFramework, BaseWorkflow, Conversation, ConversationConflict,
                 ConversationMessage, Identity, InMemoryConversationStore, PhysicalOutcome, ResumeRefused,
                 SlidingWindowMemory, Step, Steps, TurnAnswer, WorkflowRef, abandon_turn, history_messages, open_turn,
                 run_turn, turn_key)
from e2a.conformance import check_sources, failed
from e2a.port_contract import check_checkpoint_reason, check_conversation_store, check_conversation_turns
from e2a_inmemory_adapters import InMemoryCheckpointStore, InMemoryIdempotencyStore

ANA = Identity('t1', 'ana')


def new_store(redact=lambda s: s.replace('secret', '***'), clock=None):
    store = InMemoryConversationStore(retention_seconds=60, redact=redact, **({'clock': clock} if clock else {}))
    store.create(ANA, 'c', participants={'ana'})
    return store


def make(clock):
    return InMemoryConversationStore(retention_seconds=60, redact=lambda s: s.replace('secret', '***'), clock=clock)


def test_the_stores_pass_the_contract():
    assert len(check_conversation_turns(make)) == 5 and check_conversation_store(make)
    assert len(check_checkpoint_reason(lambda clock: InMemoryCheckpointStore())) == 4


# ------------------------------------------------------------------ what is stored
def user(text='q'): return {'role': 'user', 'content': text}


def answer(text='a'): return {'role': 'assistant', 'content': text}


def call(*ids, arguments=None):
    return {'role': 'assistant', 'content': '',
            'tool_calls': [{'id': i, 'name': 'find', 'arguments': arguments or {}} for i in ids]}


def result(i, text='r'): return {'role': 'tool', 'tool_call_id': i, 'content': text}


@pytest.mark.parametrize('turn', [
    [user()], [answer()], [user(), call('a')], [user(), call('a'), answer()], [user(), result('a'), answer()],
    [user(), call('a', 'b'), result('a'), answer()], [user(), call('a'), result('a'), result('a'), answer()],
    [user(), call('a', 'a'), result('a'), result('a'), answer()], [user(), user(), answer()],
    [{'role': 'system', 'content': 's'}, user(), answer()], [user(), {'role': 'odd', 'content': ''}, answer()],
    [user(), {'role': 'assistant', 'tool_calls': ['x']}, result('a'), answer()], 'text', [1], [user(object()), answer()],
    [user(), call('a', arguments={'n': float('nan')}), result('a'), answer()]])
def test_an_incomplete_turn_is_refused(turn):
    store = new_store()
    with pytest.raises(ValueError):
        store.compare_and_append(ANA, 'c', 0, ConversationMessage('m', '', turn=turn))
    assert store.load(ANA, 'c').version == 0


def test_numbers_are_redacted_and_pictures_are_not_stored():
    store = new_store(lambda s: s.replace('4111', '#'))
    store.compare_and_append(ANA, 'c', 0, ConversationMessage('m', '', turn=[
        user([{'type': 'text', 'text': 'see'}, {'type': 'image', 'media_type': 'image/png', 'data': 'QUJD'}]),
        call('a', arguments={'card': 4111, 'type': 'document', 'deep': [{'n': 1.5}]}), result('a'), answer()]))
    [entry] = store.load(ANA, 'c').messages
    assert entry.turn[0]['content'][1] == {'type': 'text', 'text': '[image not stored]'}
    assert entry.turn[1]['tool_calls'][0]['arguments'] == {'card': '#', 'type': 'document', 'deep': [{'n': 1.5}]}


def test_a_reader_cannot_change_the_history():
    store = new_store()
    source = [user('q'), answer('a')]
    store.compare_and_append(ANA, 'c', 0, ConversationMessage('m', '', turn=source))
    source[0]['content'] = 'changed'
    history_messages(store.load(ANA, 'c'))[1]['content'] = 'changed'
    assert history_messages(store.load(ANA, 'c')) == [user('q'), answer('a')]


# ------------------------------------------------------------------ one run per turn
def test_the_turn_is_reserved_before_the_work():
    store, seen = new_store(), []

    def work(history, key):
        seen.append((open_turn(store.load(ANA, 'c')), key, history))
        with pytest.raises(ConversationConflict):
            run_turn(store, ANA, 'c', 'other', 'q', lambda h, k: pytest.fail('ran'))
        assert run_turn(store, ANA, 'c', 't1', 'q', lambda h, k: pytest.fail('ran')).status == 'UNRESOLVED'
        return TurnAnswer('a')
    done = run_turn(store, ANA, 'c', 't1', 'my secret', work, expected_version=0)
    assert seen == [('t1', turn_key(ANA, 'c', 't1'), [])] and done.version == 2
    assert open_turn(store.load(ANA, 'c')) is None
    again = run_turn(store, ANA, 'c', 't1', 'my secret', lambda h, k: pytest.fail('ran'))
    assert again.status == 'REPEATED' and again.entry.turn[0]['content'] == 'my ***'
    with pytest.raises(ConversationConflict):
        run_turn(store, ANA, 'c', 't2', 'q', lambda h, k: pytest.fail('ran'), expected_version=0)
    run_turn(store, ANA, 'c', 't2', 'q2', lambda h, k: (seen.append(h), TurnAnswer('b'))[1])
    assert seen[-1] == [user('my ***'), answer('a')]


def test_a_failed_turn_is_closed_and_not_remembered():
    store = new_store()
    with pytest.raises(RuntimeError):
        run_turn(store, ANA, 'c', 't1', 'q', lambda h, k: (_ for _ in ()).throw(RuntimeError()))
    again = run_turn(store, ANA, 'c', 't1', 'q', lambda h, k: pytest.fail('ran'))
    assert again.status == 'REPEATED' and again.entry.status == 'FAILED' and not again.remembered
    run_turn(store, ANA, 'c', 't2', 'q', lambda h, k: (h == [] or pytest.fail(str(h))) and TurnAnswer('a'))


def test_a_stopped_process_leaves_the_turn_open_until_someone_closes_it():
    store = new_store()
    with pytest.raises(KeyboardInterrupt):
        run_turn(store, ANA, 'c', 't1', 'q', lambda h, k: (_ for _ in ()).throw(KeyboardInterrupt()))
    assert run_turn(store, ANA, 'c', 't1', 'q', lambda h, k: pytest.fail('ran')).status == 'UNRESOLVED'
    with pytest.raises(ConversationConflict):
        abandon_turn(store, ANA, 'c', 'other')
    assert abandon_turn(store, ANA, 'c', 't1') == 2
    assert run_turn(store, ANA, 'c', 't2', 'q', lambda h, k: TurnAnswer('a')).status == 'DONE'


def test_the_answer_survives_a_store_that_refuses_the_dialogue():
    store, ref = new_store(), WorkflowRef('w1', 'AWAITING_WEBHOOK')
    done = run_turn(store, ANA, 'c', 't1', 'q', lambda h, k: TurnAnswer('a', (call('x'),), workflow=ref))
    assert done.status == 'DONE' and done.answer.text == 'a' and not done.remembered
    assert done.entry.workflow == ref and open_turn(store.load(ANA, 'c')) is None


@pytest.mark.parametrize('conflicts, stored', [(2, True), (3, False)])
def test_a_passing_conflict_does_not_lose_the_answer(monkeypatch, conflicts, stored):
    store, left = new_store(), [conflicts]
    append = store.compare_and_append

    def busy(who, cid, version, message):
        if message.status == 'DONE' and left[0]:
            left[0] -= 1
            raise ConversationConflict('busy')
        return append(who, cid, version, message)
    monkeypatch.setattr(store, 'compare_and_append', busy)
    if stored:
        assert run_turn(store, ANA, 'c', 't1', 'q', lambda h, k: TurnAnswer('a')).remembered
    else:
        with pytest.raises(ConversationConflict):
            run_turn(store, ANA, 'c', 't1', 'q', lambda h, k: TurnAnswer('a'))
        assert open_turn(store.load(ANA, 'c')) == 't1'


def test_an_abandoned_turn_cannot_store_its_late_answer():
    store = new_store()
    with pytest.raises(ConversationConflict):
        run_turn(store, ANA, 'c', 't1', 'q', lambda h, k: (abandon_turn(store, ANA, 'c', 't1'), TurnAnswer('a'))[1])
    assert store.load(ANA, 'c').messages[-1].status == 'ABANDONED'


def test_visible_decides_what_the_model_gets():
    store = new_store()
    for i in (1, 2):
        run_turn(store, ANA, 'c', f't{i}', f'q{i}', lambda h, k: TurnAnswer('a'))
    run_turn(store, ANA, 'c', 't3', 'q3', lambda h, k: (h == [user('q2'), answer()] or pytest.fail(str(h)))
             and TurnAnswer('a'), visible=lambda entry: entry.message_id != 't1')


@pytest.mark.parametrize('given', [dict(turn_id='pending:x'), dict(turn_id=''), dict(turn_id='x' * 250),
                                   dict(question=' ')])
def test_a_wrong_call_reserves_nothing(given):
    store = new_store()
    with pytest.raises(ValueError):
        run_turn(store, ANA, 'c', given.get('turn_id', 't'), given.get('question', 'q'), lambda h, k: TurnAnswer('a'))
    assert store.load(ANA, 'c') == Conversation()


# ------------------------------------------------------------------ the window
TURNS = [m for i in range(4) for m in (user(f'q{i}'), call(f'c{i}'), result(f'c{i}', 'r' * 40), answer(f'a{i}'))]


def test_the_window_counts_turns():
    memory, system = SlidingWindowMemory(), {'role': 'system', 'content': 's'}
    assert memory.prune([system] + TURNS, None, {'memory_window_turns': 2}) == [system] + TURNS[8:]
    assert memory.prune(TURNS, None, {'memory_window_turns': 0}) == []
    assert memory.prune(TURNS) == TURNS                         # the default is 10
    with pytest.raises(ValueError):
        memory.prune(TURNS, None, {'memory_window_turns': -1})


@pytest.mark.parametrize('budget', range(0, 160, 9))
def test_a_token_limit_drops_whole_turns(budget):
    kept = SlidingWindowMemory().prune(TURNS, budget)
    assert len(kept) % 4 == 0 and kept == TURNS[len(TURNS) - len(kept):]


# ------------------------------------------------------------------ approvals
class Pay(BaseAgent):
    agent_name = 'Pay'

    def __init__(self): self.paid = []

    def _build_messages(self, state, ctx): return None

    def _act(self, state, ctx):
        self.paid.append(state['amount'])
        return [PhysicalOutcome.COMMITTED]


class Gate(BaseGovernanceFramework):
    stages = [ApprovalStage(required=lambda state, ctx: state.get('second') or not state.get('free'))]


def setup(ttl=60, *steps):
    agent = Pay()

    class Flow(BaseWorkflow):
        def _build_workflow(self, ctx): return Steps(*(steps or [Step('pay', agent, material=True)]))

        def _generate_idempotency_key(self, state, ctx): return 'k1'

        def _handle_error(self, error, state, ctx): raise error
    config = {'governance_engine': Gate(), 'checkpoint_store': InMemoryCheckpointStore(),
              'idempotency_store': InMemoryIdempotencyStore(), 'approval_ttl_seconds': ttl}
    return agent, Flow(), config


REQUEST = {'tenant_id': 't1', 'user_id': 'asker', 'amount': 5}
YES = {'approved': True, 'decided_by': 'boss'}


@pytest.fixture
def clock(monkeypatch):
    import e2a.ports
    import e2a.workflows
    import e2a_cqrs_base

    class Time:
        now = 1000.0
        time = lambda self: self.now                                        # noqa: E731
        def __getattr__(self, name): return getattr(real, name)
    real, fake = e2a.ports.time, Time()
    monkeypatch.setattr(e2a.ports, 'time', fake)
    monkeypatch.setattr(e2a.workflows, 'time', fake)
    monkeypatch.setattr(e2a_cqrs_base, 'time', fake)
    return fake


def code_of(flow, config, checkpoint_id, decision=YES):
    with pytest.raises(ResumeRefused) as e:
        flow.resume(checkpoint_id, decision, config, tenant_id='t1')
    return e.value.code


def test_an_approval_that_is_too_late_posts_nothing(clock):
    agent, flow, config = setup()
    first = flow.execute(dict(REQUEST), config)['checkpoint_id']
    clock.now += 59
    assert flow.execute(dict(REQUEST), config)['checkpoint_id'] == first       # still the same task
    clock.now += 1
    assert code_of(flow, config, first) == code_of(flow, config, first) == 'APPROVAL_EXPIRED'
    row = config['checkpoint_store'].load(first, tenant_id='t1')
    assert row['status'] == 'EXPIRED' and row['decided_by'] == 'system:expired' and agent.paid == []
    second = flow.execute(dict(REQUEST), config)['checkpoint_id']
    assert second != first
    assert flow.resume(second, YES, config, tenant_id='t1')['outcome'] == 'COMMITTED' and agent.paid == [5]


def test_a_repeat_after_the_end_gets_a_new_task(clock):
    _, flow, config = setup()
    first = flow.execute(dict(REQUEST), config)['checkpoint_id']
    clock.now += 61
    assert flow.execute(dict(REQUEST), config)['checkpoint_id'] != first
    assert code_of(flow, config, first) == 'APPROVAL_EXPIRED'


def test_without_a_limit_an_approval_waits_for_ever(clock):
    agent, flow, config = setup(None)
    paused = flow.execute(dict(REQUEST), config)['checkpoint_id']
    clock.now += 10 ** 9
    assert flow.resume(paused, YES, config, tenant_id='t1')['outcome'] == 'COMMITTED'


@pytest.mark.parametrize('ttl', [0, -1, float('nan'), float('inf')])
def test_a_wrong_limit_is_an_error(ttl):
    _, flow, config = setup(ttl)
    with pytest.raises(ValueError):
        flow.execute(dict(REQUEST), config)


def test_an_earlier_posting_stays_when_the_second_approval_ends(clock):
    one = Pay()

    class Second(Pay):
        def _prepare(self, state, ctx): state['second'] = True
    late = Second()
    _, flow, config = setup(60, Step('one', one, material=True), Step('two', late, material=True))
    paused = flow.execute(dict(REQUEST, free=True), config)
    assert paused['status'] == 'AWAITING_WEBHOOK' and one.paid == [5]
    clock.now += 61
    assert code_of(flow, config, paused['checkpoint_id']) == 'APPROVAL_EXPIRED'
    again = flow.execute(dict(REQUEST, free=True), config)
    assert again['outcome'] == 'COMMITTED' and one.paid == [5] and late.paid == []     # answered, not posted again


def test_the_reason_of_a_rejection_is_kept():
    agent, flow, config = setup()
    paused = flow.execute(dict(REQUEST, decision_reason='forged'), config)
    assert 'decision_reason' not in paused
    with pytest.raises(ValueError):
        flow.resume(paused['checkpoint_id'], dict(YES, reason='x' * 1001), config, tenant_id='t1')
    done = flow.resume(paused['checkpoint_id'], {'approved': False, 'decided_by': 'boss', 'reason': 'wrong amount'},
                       config, tenant_id='t1')
    assert done['status'] == 'REJECTED' and done['decision_reason'] == 'wrong amount' and agent.paid == []
    assert config['checkpoint_store'].load(paused['checkpoint_id'])['decision_reason'] == 'wrong amount'


def test_the_history_is_not_copied_into_the_checkpoint_and_does_not_change_the_request():
    _, flow, config = setup()
    first = flow.execute(dict(REQUEST, conversation_history=[user('private')]), config)
    second = flow.execute(dict(REQUEST, conversation_history=[]), config)
    assert first['checkpoint_id'] == second['checkpoint_id']
    assert 'private' not in json.dumps(config['checkpoint_store'].load(first['checkpoint_id']), default=str)


def test_a_command_expires_too_and_keeps_the_reason(clock):
    from test_v1220 import Orders, command, cqrs_config
    orders, config = Orders(), cqrs_config(approval_ttl_seconds=60)
    first = orders.execute(command(), config)['checkpoint_id']
    clock.now += 61
    assert code_of(orders, config, first) == 'APPROVAL_EXPIRED' and orders.commits == []
    second = orders.execute(command(), config)['checkpoint_id']
    assert second != first
    done = orders.resume(second, {'approved': False, 'decided_by': 'ravi', 'reason': 'no'}, config, tenant_id='t1')
    assert done['status'] == 'REJECTED' and done['decision_reason'] == 'no' and orders.commits == []


# ------------------------------------------------------------------ conformance
MATERIAL = "from e2a import Step, Steps\nsteps = Steps(Step('pay', agent, material=True), Step('read', agent))\n"


def test_a_material_step_without_an_approval_stage_is_a_note():
    findings = check_sources({'flow.py': MATERIAL})
    assert [(f.rule, f.line) for f in findings] == [('R4', 2)] and not failed(findings)
    assert check_sources({'flow.py': MATERIAL, 'gate.py': 'from e2a import ApprovalStage\nx = ApprovalStage()'}) == []
