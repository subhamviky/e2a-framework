"""What fails after a CQRS command was saved must not run it again, and a command that was stopped is not
recorded as done (E2A-037, issue 116; E2A-038, issue 117)."""
import asyncio

import pytest
from pydantic import BaseModel

import e2a_cqrs_base as cqrs
from e2a_inmemory_adapters import InMemoryIdempotencyStore, InMemoryTransactionalStore


class Data(BaseModel):
    sid: str
    status: str = 'ok'


class Command(cqrs.BaseCommandService):
    input_dto_model = output_dto_model = Data

    def __init__(self, flow):
        self.flow = flow

    def _step(self, name):
        self.flow.ran.append(name)
        error = self.flow.errors.get(name)
        if error and self.flow.ran.count(name) == 1:
            raise error

    def _execute_business_logic(self, dto, config, **kwargs):
        self._step('logic')
        return dto

    def _entity_key(self, dto, **kwargs): return dto.sid if self.flow.versioned else None
    def _execute_outbox_commit(self, dto, config, **kwargs): self._step('outbox')
    def _synchronize_cache(self, dto, config, **kwargs): self._step('cache')


class Flow(cqrs.BaseOrchestrator):
    def __init__(self, versioned=False, **errors):
        self.ran, self.errors, self.versioned, self.dead_letters = [], errors, versioned, []

    def _is_read_scenario(self, state, config): return False
    def _get_query_service(self, resource, config): raise NotImplementedError
    def _get_command_service(self, action, config): return Command(self)
    def _generate_idempotency_key(self, state, config, **kwargs): return state['sid']
    def _handle_error(self, error, state, config, **kwargs): state['error'] = repr(error)
    def _send_to_dlq(self, failed_keys, config=None, **kwargs): self.dead_letters += failed_keys


def stores():
    return {'idempotency_store': InMemoryIdempotencyStore(), 'transactional_store': InMemoryTransactionalStore()}


REQUEST = {'tenant_id': 't1', 'sid': 'S1'}


@pytest.mark.parametrize('versioned', [False, True])
def test_e2a_038_a_cache_failure_after_the_save_is_reported_and_not_repeated(versioned):
    flow, config = Flow(versioned, cache=ConnectionError('redis is down')), stores()
    first = flow.execute(dict(REQUEST), config)
    assert first['status'] == 'ok' and 'error' not in first and first['failed_keys'] == []
    failed = [e for e in first['message_log'] if e['event'] == 'cache_sync_failed']
    assert failed[0]['level'] == 'ERROR' and 'redis' in failed[0]['error']
    assert flow.execute(dict(REQUEST), config)['status'] == 'REPLAYED'
    assert flow.ran == ['logic', 'outbox', 'cache'] and flow.dead_letters == []


def test_e2a_038_a_missing_event_after_a_versioned_save_waits_for_reconciliation():
    flow, config = Flow(True, outbox=ConnectionError('broker')), stores()
    first = flow.execute(dict(REQUEST), config)
    assert 'broker' in first['error'] and first['outcome'] == 'UNKNOWN' and flow.dead_letters == ['S1']
    assert flow.execute(dict(REQUEST), config)['status'] == 'RECOVERY_REQUIRED'
    assert flow.ran == ['logic', 'outbox']


@pytest.mark.parametrize('step', ['logic', 'outbox'])
def test_a_failure_before_anything_was_saved_may_be_repeated(step):
    flow, config = Flow(**{step: ConnectionError('down')}), stores()
    assert 'outcome' not in flow.execute(dict(REQUEST), config)
    assert flow.execute(dict(REQUEST), config)['status'] == 'ok'


@pytest.mark.parametrize('stop', [SystemExit(1), KeyboardInterrupt(), asyncio.CancelledError()])
@pytest.mark.parametrize('step', ['logic', 'outbox', 'cache'])
def test_e2a_037_a_stopped_command_is_not_recorded_as_done(stop, step):
    flow, config = Flow(**{step: stop}), stores()
    with pytest.raises(type(stop)):
        flow.execute(dict(REQUEST), config)
    assert config['idempotency_store'].state_of('S1', 't1') == 'IN_PROGRESS'
    assert flow.execute(dict(REQUEST), config)['status'] == 'IN_PROGRESS'
    assert flow.ran.count('logic') == 1
