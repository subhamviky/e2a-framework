"""v1.30.0: the deprecated `messages` alias of the hook output log is removed; hooks must declare `agent_log`."""
import pytest

from e2a import BaseAgent, BaseWorkflow


def test_a_hook_declaring_messages_is_refused():
    class OldAgent(BaseAgent):
        agent_name = 'OldAgent'

        def _prepare(self, state, ctx, io_read, messages):
            messages.info('prepared')

        def _build_messages(self, state, ctx):
            return None

    state = OldAgent().run({'tenant_id': 't1'})
    assert state['errors'] and "'messages' is not available in prepare" in state['errors'][0]


def test_a_super_hook_call_passing_messages_keyword_is_refused():
    class OldConfirm(BaseAgent):
        agent_name = 'OldConfirm'

        def _build_messages(self, state, ctx):
            return None

        def _confirm(self, state, ctx, io_read, outcomes, agent_log):
            return super()._confirm(state, ctx, io_read, outcomes, messages=agent_log)

    with pytest.raises(TypeError, match='messages'):
        OldConfirm()._confirm({}, None, None, [], [])


def test_a_workflow_error_hook_declaring_messages_is_refused():
    class Flow(BaseWorkflow):
        def _build_workflow(self, ctx):
            raise RuntimeError('broken')

        def _generate_idempotency_key(self, state, ctx):
            return 'k'

        def _handle_error(self, error, state, ctx, messages):
            pass

    with pytest.raises(TypeError, match="'messages' is not available in handle_error"):
        Flow().execute({'tenant_id': 't1'}, {}, idempotency_key='k')
