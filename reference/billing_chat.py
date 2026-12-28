"""A billing chat with memory and an approval, offline (v1.27.0).

    python reference/billing_chat.py

The customer asks about an invoice and wants a credit. The model proposes, a second person approves, and a step
without a model posts what was approved. run_turn() keeps each question from running twice, and the history window
lets the model resolve "it" in the next question.
"""
import json
import re

from e2a import (ApprovalStage, BaseAgent, BaseGovernanceFramework, BaseWorkflow, FirewallStage, Identity,
                 InMemoryConversationStore, PhysicalOutcome, Step, Steps, TurnAnswer, run_turn)
from e2a_inmemory_adapters import InMemoryCheckpointStore, InMemoryIdempotencyStore
from e2a_simulated_llm import SimulatedLLMService

INVOICES = {'INV-7': {'total': 120, 'late_fee': 15}}
EMAIL = re.compile(r'\S+@\S+')


class BillingModel(SimulatedLLMService):
    """Stands in for a real model. It sees only the messages, as a real one does."""

    async def _dispatch_upstream_call(self, messages, *args, **kwargs):
        invoice = next((found[-1] for m in reversed(messages)
                        if (found := re.findall(r'INV-\d+', str(m['content'])))), None)
        fee = INVOICES.get(invoice, {}).get('late_fee', 0)
        wants_credit = 'credit' in messages[-1]['content']
        return {'text': json.dumps({'invoice': invoice, 'credit': fee if wants_credit else 0,
                                    'reply': f'{invoice} has a late fee of {fee}.' if invoice else 'Which invoice?'})}


class ProposeAgent(BaseAgent):
    """Reads and proposes. It cannot post: it has no _act()."""
    agent_name = 'propose'

    def _build_messages(self, state, ctx):
        return [{'role': 'system', 'content': 'You answer billing questions as JSON.'},
                *state.get('conversation_history', []), {'role': 'user', 'content': state['query']}]

    def _evaluate_output(self, response, state, ctx):
        proposal = json.loads(response['text'])
        known = INVOICES.get(proposal['invoice'])
        if proposal['credit'] and not (known and 0 < proposal['credit'] <= known['late_fee']):
            return 0.0                                  # the code checks what the model proposes
        state['proposal'] = proposal
        return 1.0

    def _fallback(self, state, ctx):
        return {'text': 'I cannot answer this.'}


class PostCreditAgent(BaseAgent):
    """Posts the approved proposal. No model step, so nothing changes after the approval."""
    agent_name = 'post_credit'

    def __init__(self, ledger):
        self.ledger = ledger

    def _build_messages(self, state, ctx):
        return None

    def _act(self, state, ctx):
        self.ledger[ctx.idempotency_key] = (state['proposal']['invoice'], state['proposal']['credit'])
        return [PhysicalOutcome.COMMITTED]


class BillingGovernance(BaseGovernanceFramework):
    """Screens every text, and asks a person before a credit is posted."""
    stages = [FirewallStage(injection_patterns=[r'ignore (all|previous) instructions']),
              ApprovalStage(required=lambda state, ctx: bool(state.get('proposal', {}).get('credit')),
                            reason='a credit needs a second person')]


class BillingWorkflow(BaseWorkflow):
    """Propose, then post if there is a credit."""

    def __init__(self, ledger):
        self.ledger = ledger

    def _build_workflow(self, ctx):
        return Steps(Step('propose', ProposeAgent()),
                     Step('post', PostCreditAgent(self.ledger), material=True,
                          when=lambda state: bool(state['proposal']['credit'])))

    def _generate_idempotency_key(self, state, ctx):
        raise ValueError('a chat turn brings its key')

    def _handle_error(self, error, state, ctx):
        state['error'] = type(error).__name__


class BillingChat:
    """The application: it owns the stores, and what the customer is told."""

    def __init__(self):
        self.ledger = {}
        self.workflow = BillingWorkflow(self.ledger)
        self.store = InMemoryConversationStore(retention_seconds=1800, redact=lambda s: EMAIL.sub('[email]', s))
        self.config = {'llm_service': BillingModel({}), 'governance_engine': BillingGovernance(),
                       'checkpoint_store': InMemoryCheckpointStore(), 'idempotency_store': InMemoryIdempotencyStore(),
                       'approval_ttl_seconds': 3600, 'memory_window_turns': 5}

    def ask(self, who, conversation_id, turn_id, question):
        """One question of the customer."""
        def work(history, key):
            state = self.workflow.execute({'tenant_id': who.tenant_id, 'user_id': who.subject, 'query': question,
                                           'conversation_history': history}, self.config, idempotency_key=key)
            if state.get('status') == 'AWAITING_WEBHOOK':
                return TurnAnswer.from_state(state, text=f"A credit of {state['proposal']['credit']} for "
                                             f"{state['proposal']['invoice']} waits for approval.")
            if state.get('refusal'):
                return TurnAnswer.from_state(state, text='I cannot help with this request.')
            return TurnAnswer.from_state(state, text=state.get('proposal', {}).get('reply', 'I cannot answer this.'))
        return run_turn(self.store, who, conversation_id, turn_id, question, work, config=self.config)

    def decide(self, tenant_id, checkpoint_id, decided_by, approved, reason=''):
        """The decision of the second person, outside the chat."""
        return self.workflow.resume(checkpoint_id, {'approved': approved, 'decided_by': decided_by, 'reason': reason},
                                    self.config, tenant_id=tenant_id)


def main():
    """Plays one conversation and returns what the smoke test checks."""
    chat, customer = BillingChat(), Identity('acme', 'ana')
    chat.store.create(customer, 'c1', participants={'ana'})
    first = chat.ask(customer, 'c1', 'q1', 'What is open on INV-7? Write to ana@example.com')
    second = chat.ask(customer, 'c1', 'q2', 'Please credit it')
    again = chat.ask(customer, 'c1', 'q2', 'Please credit it')
    before = dict(chat.ledger)
    done = chat.decide('acme', second.answer.workflow.workflow_id, 'boss', True)
    for turn in (first, second):
        print(turn.status, '|', turn.answer.text)
    print(again.status, '| the retry ran nothing')
    print('posted:', list(chat.ledger.values()))
    return chat, first, second, again, before, done


if __name__ == '__main__':
    main()
