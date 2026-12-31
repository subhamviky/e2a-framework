"""v1.29.0: the hooks' output log is `agent_log` (`messages` works for one more release and warns), and an
AI-DLC build records the coding convention of the project it scaffolded."""
import json
import sys
import types
import warnings
from pathlib import Path

import pytest

from e2a import BaseAgent, BaseWorkflow


class Renamed(BaseAgent):
    agent_name = 'Renamed'

    def _prepare(self, state, ctx, io_read, agent_log):
        agent_log.info('prepared')

    def _build_messages(self, state, ctx):
        return None


def old_agent():
    """Defined in a function: the old name warns when a hook is called, not when the class is defined."""
    class Old(BaseAgent):
        agent_name = 'Old'

        def _prepare(self, state, ctx, io_read, messages):
            messages.info('prepared')

        def _build_messages(self, state, ctx):
            return None

        def _confirm(self, state, ctx, io_read, outcomes, messages):
            return super()._confirm(state, ctx, io_read, outcomes, messages=messages)

        def _handle_error(self, error, state, ctx, messages, failed_keys):
            super()._handle_error(error, state=state, ctx=ctx, messages=messages)

    return Old


def run(agent):
    log: list = []
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        state = agent.run({'tenant_id': 't1'}, message_log=log)
    renamed = [str(w.message) for w in caught if 'agent_log' in str(w.message)]
    return state, [entry.get('message') or entry.get('event') for entry in log], renamed


def test_a_hook_receives_the_log_under_its_new_name():
    state, events, renamed = run(Renamed())
    assert 'failure' not in state and renamed == []
    assert 'prepared' in str(events)


def test_the_old_name_still_receives_it_and_warns():
    state, events, renamed = run(old_agent()())
    assert 'failure' not in state, state
    assert 'prepared' in str(events)
    assert any('_prepare' in text for text in renamed) and any('_confirm' in text for text in renamed)


def test_an_old_override_can_still_call_the_base_hook_by_keyword():
    class Fails(old_agent()):
        def _prepare(self, state, ctx, io_read, messages):
            raise ValueError('no facts')

    state, events, renamed = run(Fails())
    assert state['errors'] == ['no facts']
    assert 'agent_error' in str(events), events
    assert any('_handle_error' in text for text in renamed)


def test_a_workflow_error_hook_takes_either_name():
    class Breaks(BaseAgent):
        agent_name = 'Breaks'

        def _build_messages(self, state, ctx):
            return None

    seen = []

    class Flow(BaseWorkflow):
        def _build_workflow(self, ctx):
            raise RuntimeError('broken')

        def _generate_idempotency_key(self, state, ctx):
            return 'k'

        def _handle_error(self, error, state, ctx, agent_log):
            agent_log.error('flow_failed')
            seen.append(str(error))

    Flow().execute({'tenant_id': 't1'}, {}, idempotency_key='k')
    assert seen == ['broken']


# ------------------------------------------------------------------ the build records the convention (AC-G17)
@pytest.fixture
def aidlc(monkeypatch):
    dpw, base = types.ModuleType('developer_platform_workflow'), types.ModuleType('a2c_base')
    answer = {}

    class G2C:
        def __init__(self, config=None): pass
        def generate(self, request, config): return dict(answer)

    dpw.DeveloperPlatformWorkflow, base.SDLCWorkflow, base.DevPlatformValidationService = G2C, object, object
    monkeypatch.setitem(sys.modules, 'developer_platform_workflow', dpw)
    monkeypatch.setitem(sys.modules, 'a2c_base', base)
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / 'reference'))
    monkeypatch.delitem(sys.modules, 'ai_dlc_pipeline', raising=False)
    import ai_dlc_pipeline
    monkeypatch.delitem(sys.modules, 'ai_dlc_pipeline')

    class Passes:
        def run_pipeline(self, config, **kwargs): return {'status': 'SUCCESS'}

    def build(scaffold_result):
        answer.update({'success': True, 'status': 'generated', 'scaffold_result': scaffold_result})
        config = {'static_pipeline': Passes()}
        return ai_dlc_pipeline.AIDLCPipelineOrchestrator(config).execute_pipeline(
            {'tenant_id': 't', 'context': {'project_name': 'pay', 'runtime': 'python'}}, config)
    return build


@pytest.mark.parametrize('record, expected', [
    ({'coding_convention': {'profile': 'prefix-style'}}, {'profile': 'prefix-style'}),
    ({'state': 'complete'}, {'profile': 'none'}),
])
def test_the_result_records_the_projects_convention(aidlc, tmp_path, record, expected):
    (tmp_path / '.a2c').mkdir()
    (tmp_path / '.a2c' / 'scaffold.json').write_text(json.dumps(record), encoding='utf-8')
    result = aidlc({'success': True, 'project_root': str(tmp_path)})
    assert result['success'], result.get('errors')
    assert result['coding_convention'] == expected


def test_a_build_without_a_project_record_says_nothing(aidlc, tmp_path):
    assert 'coding_convention' not in aidlc({})
    assert 'coding_convention' not in aidlc({'success': True, 'project_root': str(tmp_path)})
