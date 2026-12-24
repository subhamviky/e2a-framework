"""E2A-036 (issue 115): the database applies a write, its response is lost, and the cloud SDK sends the same
write again by itself. The second attempt loses its condition to the first one. The adapter must recognise
its own write: a saved row is COMMITTED, a recorded decision is True, an own claim is CLAIMED."""
import pytest

from e2a import ClaimStatus
from e2a_adapters.aws import (DynamoDBCheckpointStore, DynamoDBIdempotencyStore, DynamoDBLease,
                              DynamoDBTransactionalStore)
from e2a_adapters.cas import (CasCheckpointStore, CasIdempotencyStore, CasLease, CasTransactionalStore,
                              InMemoryCasBackend)
from test_dynamodb import table  # noqa: F401  (the moto table fixture)


class SentTwice:
    """A boto3 client whose next conditional update is sent again after its response was lost."""
    def __init__(self, client):
        self._client, self.lose, self.between = client, False, None

    def __getattr__(self, name):
        return getattr(self._client, name)

    def update_item(self, **kwargs):
        if self.lose and 'ConditionExpression' in kwargs:
            self.lose = False
            self._client.update_item(**kwargs)
            if self.between:
                self.between()
        return self._client.update_item(**kwargs)


class SentTwiceBackend(InMemoryCasBackend):
    lose, between = False, None

    def _twice(self, write):
        if self.lose:
            self.lose = False
            assert write()
            if self.between:
                self.between()
        return write()

    def create(self, key, doc, ttl_at=None):
        return self._twice(lambda: InMemoryCasBackend.create(self, key, doc, ttl_at))

    def replace(self, key, doc, token, ttl_at=None):
        return self._twice(lambda: InMemoryCasBackend.replace(self, key, doc, token, ttl_at))

    def commit(self, key, doc, token, outbox, records):
        return self._twice(lambda: InMemoryCasBackend.commit(self, key, doc, token, outbox, records))


@pytest.fixture(params=['dynamodb', 'cas'])
def stores(request):
    """(the wire that loses a response, a function that builds each store on it)"""
    if request.param == 'cas':
        wire = SentTwiceBackend()
        kinds = {'rows': CasTransactionalStore, 'claims': CasIdempotencyStore, 'lease': CasLease,
                 'checkpoints': CasCheckpointStore}
        return wire, lambda kind, **kw: kinds[kind](wire, **kw)
    t = request.getfixturevalue('table')
    wire = SentTwice(t.meta.client.meta and __import__('boto3').client('dynamodb', region_name='eu-west-1'))
    kinds = {'rows': DynamoDBTransactionalStore, 'claims': DynamoDBIdempotencyStore, 'lease': DynamoDBLease,
             'checkpoints': DynamoDBCheckpointStore}
    return wire, lambda kind, **kw: kinds[kind](client=wire, table_name=t.name, **kw)


@pytest.mark.parametrize('expected', [None, 1])
def test_a_saved_row_is_committed_and_not_a_conflict(stores, expected):
    wire, build = stores
    rows = build('rows')
    if expected:
        assert rows.put_if_version('acct', {'balance': 100}, None).committed
    wire.lose = True
    result = rows.put_if_version('acct', {'balance': 70}, expected)
    assert result.committed and result.version == (expected or 0) + 1
    assert rows.get_versioned('acct') == ({'balance': 70}, (expected or 0) + 1)


def test_one_debit_is_applied_once_by_the_reload_loop(stores):
    wire, build = stores
    rows = build('rows')
    rows.put_if_version('acct', {'balance': 100}, None)
    wire.lose = True
    while True:                              # the port contract: on CONFLICT, reload and decide again
        value, version = rows.get_versioned('acct')
        if rows.put_if_version('acct', {'balance': value['balance'] - 30}, version).committed:
            break
    assert rows.get('acct') == {'balance': 70}


def test_another_writer_is_still_a_conflict(stores):
    wire, build = stores
    rows, other = build('rows'), build('rows')
    rows.put_if_version('acct', {'balance': 100}, None)
    assert other.put_if_version('acct', {'balance': 50}, 1).committed
    result = rows.put_if_version('acct', {'balance': 70}, 1)
    assert result.status == 'CONFLICT' and result.current_version == 2


def test_the_same_values_from_another_caller_are_a_conflict(stores):
    wire, build = stores
    first, second = build('rows'), build('rows')
    assert first.put_if_version('acct', {'balance': 70}, None).committed
    assert not second.put_if_version('acct', {'balance': 70}, None).committed


def test_the_owner_of_a_claim_gets_it_and_can_settle_it(stores):
    wire, build = stores
    claims = build('claims')
    wire.lose = True
    assert claims.claim('k', tenant_id='t', owner='me', fingerprint='f').status == ClaimStatus.CLAIMED
    # a second caller with the same correlation id is not the owner of this attempt
    assert claims.claim('k', tenant_id='t', owner='me', fingerprint='f').status == ClaimStatus.IN_PROGRESS
    wire.lose = True
    assert claims.complete('k', {'n': 1}, tenant_id='t', owner='me')
    assert claims.claim('k', tenant_id='t', owner='x', fingerprint='f').result == {'n': 1}


def test_a_recovered_claim_belongs_to_the_reconciler(stores):
    wire, build = stores
    claims = build('claims', clock=lambda: 1000.0)
    claims.claim('k', tenant_id='t', owner='crashed', lease_seconds=10)
    later = build('claims', clock=lambda: 2000.0)
    wire.lose = True
    assert later.claim('k', tenant_id='t', owner='reconciler', recover=True).status == ClaimStatus.CLAIMED


def test_a_recorded_decision_is_true_once(stores):
    wire, build = stores
    checkpoints = build('checkpoints')
    checkpoints.save({'checkpoint_id': 'c', 'tenant_id': 't', 'status': 'PENDING'}, tenant_id='t')
    wire.lose = True
    assert checkpoints.decide('c', 'APPROVED', 'ravi', tenant_id='t')
    assert not checkpoints.decide('c', 'APPROVED', 'ravi', tenant_id='t')
    assert checkpoints.load('c', tenant_id='t')['status'] == 'APPROVED'


def test_the_holder_of_a_lease_gets_its_handle(stores):
    wire, build = stores
    lease = build('lease')
    wire.lose = True
    handle = lease.acquire('job', 60)
    assert handle and handle.fencing_token == 1 and lease.acquire('job', 60) is None
    wire.lose = True
    assert lease.renew(handle, 60)
