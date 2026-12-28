"""v1.26.0: what an approval covers, and a context budget that keeps tool calls whole."""
import pytest

from e2a import (ApprovalStage, BaseAgent, BaseGovernanceFramework, BaseWorkflow, NFRViolationError, PhysicalOutcome,
                 Step, Steps)
from e2a_inmemory_adapters import InMemoryCheckpointStore, InMemoryIdempotencyStore
from e2a_simulated_llm import SimulatedLLMService


# ------------------------------------------------------------------ an approval covers what was seen
class CountingLLM(SimulatedLLMService):
    count = 0

    async def _dispatch_upstream_call(self, *args, **kwargs):
        self.count += 1
        return {'text': str(100 * self.count)}


class ModelPays(BaseAgent):
    agent_name = 'ModelPays'

    def __init__(self): self.paid = []

    def _build_messages(self, state, ctx): return [{'role': 'user', 'content': 'How much?'}]

    def _evaluate_output(self, response, state, ctx):
        state['amount'] = response['text']
        return 1.0

    def _fallback(self, state, ctx): return {'text': ''}

    def _act(self, state, ctx):
        self.paid.append(state['amount'])
        return [PhysicalOutcome.COMMITTED]


class Propose(ModelPays):
    agent_name = 'Propose'
    _act = BaseAgent._act


class Pay(ModelPays):
    agent_name = 'Pay'

    def _build_messages(self, state, ctx): return None


class Gate(BaseGovernanceFramework):
    stages = [ApprovalStage(required=lambda state, ctx: state.get('gate', True))]


class ProposalGate(BaseGovernanceFramework):
    stages = [ApprovalStage(required=lambda state, ctx: 'amount' in state)]


def flow_of(*steps):
    class Flow(BaseWorkflow):
        def _build_workflow(self, ctx): return Steps(*steps)

        def _generate_idempotency_key(self, state, ctx): return 'k1'

        def _handle_error(self, error, state, ctx): raise error
    return Flow()


def config_with(gate):
    return {'llm_service': CountingLLM({}), 'governance_engine': gate, 'checkpoint_store': InMemoryCheckpointStore(),
            'idempotency_store': InMemoryIdempotencyStore()}


def approve(flow, config, checkpoint_id):
    return flow.resume(checkpoint_id, {'approved': True, 'decided_by': 'boss'}, config, tenant_id='t1')


def test_a_model_called_after_the_approval_cannot_choose_what_is_posted():
    agent, config = ModelPays(), config_with(Gate())
    flow = flow_of(Step('pay', agent, material=True))
    paused = flow.execute({'tenant_id': 't1', 'user_id': 'asker'}, config)
    assert paused['status'] == 'AWAITING_WEBHOOK'
    state = approve(flow, config, paused['checkpoint_id'])
    assert state['refusal']['code'] == 'MODEL_AFTER_APPROVAL' and state['refusal']['retryable'] is False
    assert agent.paid == [] and config['llm_service'].count == 0


def test_a_proposal_that_was_seen_is_posted_as_it_was_approved():
    pay, config = Pay(), config_with(ProposalGate())
    flow = flow_of(Step('propose', Propose()), Step('pay', pay, material=True))
    paused = flow.execute({'tenant_id': 't1', 'user_id': 'asker'}, config)
    seen = config['checkpoint_store'].load(paused['checkpoint_id'], config, tenant_id='t1')['state']['amount']
    state = approve(flow, config, paused['checkpoint_id'])
    assert state['outcome'] == 'COMMITTED' and pay.paid == [seen] and config['llm_service'].count == 1


def test_an_agent_whose_act_ignores_the_answer_can_say_so():
    class Confirms(ModelPays):
        act_uses_model_output = False

        def _act(self, state, ctx):
            self.paid.append(state['order_amount'])
            return [PhysicalOutcome.COMMITTED]

    agent, config = Confirms(), config_with(Gate())
    flow = flow_of(Step('pay', agent, material=True))
    paused = flow.execute({'tenant_id': 't1', 'user_id': 'asker', 'order_amount': 7}, config)
    assert approve(flow, config, paused['checkpoint_id'])['outcome'] == 'COMMITTED' and agent.paid == [7]


def test_without_an_approval_nothing_changes():
    agent, config = ModelPays(), config_with(Gate())
    state = flow_of(Step('pay', agent, material=True)).execute({'tenant_id': 't1', 'gate': False}, config)
    assert state['outcome'] == 'COMMITTED' and agent.paid == ['100']


# ------------------------------------------------------------------ the context budget
def call(*ids, text='', arguments=None):
    return {'role': 'assistant', 'content': text,
            'tool_calls': [{'id': i, 'name': 'lookup', 'arguments': arguments or {}} for i in ids]}


def result(call_id, text): return {'role': 'tool', 'tool_call_id': call_id, 'content': text}


def fit(messages, budget): return SimulatedLLMService({})._manage_context_budget(messages, budget, None, {})


def whole(messages):
    """Every result has its call, and every call has its result."""
    asked = [c['id'] for m in messages for c in m.get('tool_calls') or []]
    return asked == [m['tool_call_id'] for m in messages if m['role'] == 'tool']


HISTORY = [{'role': 'system', 'content': 'rules'}, {'role': 'user', 'content': 'first ' * 40},
           call('a', 'b'), result('a', 'R' * 800), result('b', 'ok'),
           {'role': 'assistant', 'content': 'done'}, call('c', text='t' * 300), result('c', 'S' * 200),
           {'role': 'user', 'content': 'next'}]


@pytest.mark.parametrize('budget', range(20, 460, 7))
def test_a_tool_call_and_its_results_are_kept_or_dropped_together(budget):
    kept = fit(HISTORY, budget)
    assert whole(kept) and kept[0] == HISTORY[0] and kept[-1] == HISTORY[-1]
    assert kept == [HISTORY[0]] + HISTORY[len(HISTORY) - len(kept) + 1:]       # one recent window


def test_the_newest_result_keeps_its_call_or_is_refused():
    messages = [{'role': 'user', 'content': 'q' * 400}, call('a', text='t' * 800), result('a', 'R' * 400)]
    assert fit(messages, 330) == messages[1:]
    with pytest.raises(NFRViolationError):                  # it was a result without its call before
        fit(messages, 150)


def test_a_priority_on_a_result_keeps_its_call():
    messages = [call('a', text='t' * 100), dict(result('a', 'R'), priority=1), {'role': 'user', 'content': 'x' * 400},
                {'role': 'user', 'content': 'next'}]
    assert fit(messages, 60) == [messages[0], messages[1], messages[3]]


def test_the_arguments_of_a_tool_call_count():
    service = SimulatedLLMService({})
    assert service._estimate_tokens(call('a', arguments={'q': 'z' * 4000})) > 1000
    assert service._estimate_tokens({'role': 'user', 'content': 'x' * 40}) == 14       # text as before
