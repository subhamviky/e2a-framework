"""e2a-adapters 1.16.0: a tenant or table name that contains '#' has its own records, and SQS FIFO queues work."""
import json
import os
import uuid

import boto3
import pytest
from moto import mock_aws

from e2a import ClaimStatus
from e2a.port_contract import FakeClock, check_idempotency_store, check_idempotency_tenants
from e2a_adapters import RecoveryRequired
from e2a_adapters.aws import DynamoDBIdempotencyStore, DynamoDBTransactionalStore, SQSBroker, SQSLambdaBatch
from e2a_adapters.cas import CasIdempotencyStore, CasTransactionalStore, InMemoryCasBackend

SCHEMA = {'BillingMode': 'PAY_PER_REQUEST',
          'KeySchema': [{'AttributeName': 'pk', 'KeyType': 'HASH'}, {'AttributeName': 'sk', 'KeyType': 'RANGE'}],
          'AttributeDefinitions': [{'AttributeName': n, 'AttributeType': 'S'} for n in ('pk', 'sk')]}
NOW = 1_800_000_000.0


class Dynamo:
    """The two DynamoDB stores, and the raw items behind them."""

    def __init__(self, client, name='state'):
        self.client, self.name, self.clock = client, name, FakeClock(NOW)
        self.claims = DynamoDBIdempotencyStore(client=client, table_name=name, clock=self.clock)
        self.rows = DynamoDBTransactionalStore(client=client, table_name=name, clock=self.clock)

    def keys(self):
        return sorted((i['pk']['S'], i['sk']['S']) for i in self.client.scan(TableName=self.name)['Items'])

    def old_record(self, key, **fields):
        item = {k: {'N': str(v)} if isinstance(v, (int, float)) else {'S': v} for k, v in fields.items()}
        self.client.put_item(TableName=self.name, Item={
            'pk': {'S': 'E2A#' + key}, 'sk': {'S': key.split('#')[0].lower()}, **item})


class Cas:
    """The engine that Firestore and Cosmos DB share, on a backend (default: in memory)."""

    def __init__(self, backend=None):
        self.backend, self.clock = backend or InMemoryCasBackend(), FakeClock(NOW)
        self.claims, self.rows = CasIdempotencyStore(self.backend, self.clock), CasTransactionalStore(self.backend, self.clock)

    def keys(self):
        return sorted(self.backend._docs)

    def old_record(self, key, **fields):
        assert self.backend.create(key, fields)


@pytest.fixture(params=['dynamodb', 'cas'])
def db(request, monkeypatch):
    if request.param == 'cas':
        yield Cas()
        return
    for name in ('AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY'):
        monkeypatch.setenv(name, 'testing')
    with mock_aws():
        client = boto3.client('dynamodb', region_name='us-east-1')
        client.create_table(TableName='state', **SCHEMA)
        yield Dynamo(client)


# ------------------------------------------------------------------ names with '#' (E2A-061)
def test_e2a_061_two_tenants_never_share_a_claim(db):
    assert len(check_idempotency_tenants(lambda clock: db.claims)) == 30


def test_e2a_061_two_tables_never_share_a_row(db):
    for first, second in ((('a', 'b#k'), ('a#b', 'k')), (('a#c', 'k'), ('a', 'c#k'))):
        for table, key in (first, second):
            assert db.rows.put_if_version(key, {'of': table}, None, table_or_collection_name=table).version == 1
        for table, key in (first, second):
            assert db.rows.get(key, table_or_collection_name=table) == {'of': table}
            assert db.rows.put(key, {'of': table, 'n': 2}, table_or_collection_name=table)
            assert db.rows.get_versioned(key, table_or_collection_name=table) == ({'of': table, 'n': 2}, 2)
        assert db.rows.delete(second[1], table_or_collection_name=second[0]) is True
        assert db.rows.delete(second[1], table_or_collection_name=second[0]) is False
        assert db.rows.get(first[1], table_or_collection_name=first[0])['of'] == first[0]


def test_e2a_061_names_without_the_sign_keep_their_keys(db):
    """Byte for byte what e2a-adapters 1.15.0 wrote, or existing claims would be run again."""
    for tenant, key in (('acme', 'req-1'), (None, 'req-1'), ('acme', 'west#order-1'), ('100%', 'a%23b'), ('a:b/c', 'x y')):
        db.claims.claim(key, tenant_id=tenant)
    db.rows.put('k', {})
    db.rows.put('b#k', {}, table_or_collection_name='a%')
    db.rows.put_if_version('b/k', {}, None, table_or_collection_name='a')
    expected = ['IDEM#-#req-1', 'IDEM#100%#a%23b', 'IDEM#a:b/c#x y', 'IDEM#acme#req-1', 'IDEM#acme#west#order-1',
                'ROW#a#b/k', 'ROW#a%#b#k', 'ROW#default#k']
    if isinstance(db, Dynamo):
        expected = [('E2A#' + k, k.split('#')[0].lower()) for k in expected]
    assert db.keys() == sorted(expected)


def test_e2a_061_stored_records_of_names_without_the_sign_are_still_found(db):
    db.old_record('IDEM#acme#west#order-1', state='SUCCEEDED', owner='o', lease_until=NOW, result='{"ok":true}')
    replay = db.claims.claim('west#order-1', tenant_id='acme')
    assert (replay.status, replay.result) == (ClaimStatus.REPLAY, {'ok': True})
    db.old_record('ROW#a#b#k', value='{"v":1}', version=1)
    assert db.rows.get_versioned('b#k', table_or_collection_name='a') == ({'v': 1}, 1)


@pytest.mark.parametrize('state', ['SUCCEEDED', 'IN_PROGRESS', 'UNKNOWN', 'FAILED_RETRYABLE', 'FAILED_FINAL'])
def test_e2a_061_an_old_claim_of_such_a_tenant_needs_recovery(db, state):
    db.old_record('IDEM#acme#west#order-1', state=state, owner='o', lease_until=NOW + 60, result='{"iban":"PRIVATE"}')
    before = db.keys()
    for _ in range(2):                                # each repeat gets the same answer
        answer = db.claims.claim('order-1', tenant_id='acme#west', fingerprint='f')
        assert (answer.status, answer.result) == (ClaimStatus.RECOVERY_REQUIRED, None)
    assert db.claims.state_of('order-1', 'acme#west') == 'UNKNOWN'
    assert db.claims.complete('order-1', {'x': 1}, tenant_id='acme#west', owner='o') is False
    assert db.keys() == before                        # nothing was claimed or written


@pytest.mark.parametrize('state, until, taken', [
    ('UNKNOWN', NOW, True), ('FAILED_RETRYABLE', NOW, True), ('IN_PROGRESS', NOW - 1, True),
    ('IN_PROGRESS', NOW + 60, False), ('SUCCEEDED', NOW, False), ('FAILED_FINAL', NOW, False)])
def test_e2a_061_a_reconciler_settles_an_old_claim_once(db, state, until, taken):
    db.old_record('IDEM#acme#west#order-1', state=state, owner='o', lease_until=until, result='{"iban":"PRIVATE"}')
    kw = dict(tenant_id='acme#west')
    first = db.claims.claim('order-1', recover=True, **kw)
    assert first.status == (ClaimStatus.CLAIMED if taken else ClaimStatus.RECOVERY_REQUIRED) and first.result is None
    if taken:
        assert db.claims.claim('order-1', recover=True, **kw).status == ClaimStatus.IN_PROGRESS
        assert db.claims.complete('order-1', {'done': 1}, owner=first.owner, **kw) is True
        assert db.claims.claim('order-1', **kw).result == {'done': 1}


def test_e2a_061_an_old_claim_does_not_outlive_its_expiry(db):
    db.old_record('IDEM#acme#west#order-1', state='SUCCEEDED', owner='o', lease_until=NOW, expires_at=NOW + 10)
    assert db.claims.claim('order-1', tenant_id='acme#west').status == ClaimStatus.RECOVERY_REQUIRED
    db.clock.advance(10)
    assert db.claims.claim('order-1', tenant_id='acme#west').status == ClaimStatus.CLAIMED


def test_e2a_061_an_old_row_of_such_a_table_is_neither_shown_nor_replaced(db):
    db.old_record('ROW#a#b#k', value='{"v":"PRIVATE"}', version=1)
    before, table = db.keys(), {'table_or_collection_name': 'a#b'}
    for call in (lambda: db.rows.get('k', **table), lambda: db.rows.get_versioned('k', **table),
                 lambda: db.rows.put('k', {}, **table), lambda: db.rows.put_if_version('k', {}, None, **table),
                 lambda: db.rows.delete('k', **table)):
        with pytest.raises(RecoveryRequired, match='RECOVERY_REQUIRED') as refused:
            call()
        assert 'PRIVATE' not in str(refused.value)
    assert db.keys() == before
    db.rows.put('b#k', {'v': 2}, table_or_collection_name='a')          # now the record says whose it is
    assert db.rows.get('k', **table) is None


def test_e2a_061_a_tenant_with_the_sign_meets_the_whole_contract(db):
    class Renamed:
        def __init__(self, store): self.store = store

        def claim(self, key, **kw): return self.store.claim(key, **self._kw(kw))

        def complete(self, key, result, **kw): return self.store.complete(key, result, **self._kw(kw))

        def fail(self, key, **kw): return self.store.fail(key, **self._kw(kw))

        @staticmethod
        def _kw(kw): return {**kw, 'tenant_id': f"#{kw['tenant_id']}#%"}

    def make(clock):
        db.claims.clock = clock
        return Renamed(db.claims)
    race = 1 if isinstance(db, Dynamo) else 8         # moto is not atomic: that race runs on DynamoDB Local
    assert len(check_idempotency_store(make, race=race)) == 24 - (race == 1)


def on_a_real_backend(claims, rows, backend=None):
    assert len(check_idempotency_tenants(claims)) == 30
    store = rows(FakeClock())
    store.put_if_version('b#k', {'v': 1}, None, table_or_collection_name='a')
    assert store.get('k', table_or_collection_name='a#b') is None
    assert store.put_if_version('k', {'v': 2}, None, table_or_collection_name='a#b').committed
    assert (store.get('b#k', table_or_collection_name='a'), store.get('k', table_or_collection_name='a#b')) == (
        {'v': 1}, {'v': 2})
    if backend is not None:
        backend.create('IDEM#acme#west#old', {'state': 'SUCCEEDED', 'owner': 'o', 'result': '{"p":1}'})
        answer = claims(FakeClock()).claim('old', tenant_id='acme#west')
        assert (answer.status, answer.result) == (ClaimStatus.RECOVERY_REQUIRED, None)


@pytest.mark.skipif(not os.getenv('DYNAMODB_LOCAL_ENDPOINT'), reason='DYNAMODB_LOCAL_ENDPOINT not set')
def test_e2a_061_on_dynamodb_local():
    client = boto3.client('dynamodb', region_name='eu-west-1', endpoint_url=os.environ['DYNAMODB_LOCAL_ENDPOINT'],
                          aws_access_key_id='local', aws_secret_access_key='local')
    name = f'e2a-{uuid.uuid4().hex[:8]}'
    client.create_table(TableName=name, **SCHEMA)
    try:
        on_a_real_backend(lambda c: DynamoDBIdempotencyStore(client=client, table_name=name, clock=c),
                          lambda c: DynamoDBTransactionalStore(client=client, table_name=name, clock=c))
        Dynamo(client, name).old_record('IDEM#acme#west#old', state='SUCCEEDED', owner='o', result='{"p":1}')
        assert DynamoDBIdempotencyStore(client=client, table_name=name).claim(
            'old', tenant_id='acme#west').status == ClaimStatus.RECOVERY_REQUIRED
    finally:
        client.delete_table(TableName=name)


@pytest.mark.skipif(not os.getenv('FIRESTORE_EMULATOR_HOST'), reason='FIRESTORE_EMULATOR_HOST not set')
def test_e2a_061_on_firestore():
    from google.cloud import firestore
    from e2a_adapters.gcp import FirestoreIdempotencyStore, FirestoreTransactionalStore
    client, name = firestore.Client(project='demo-e2a-adapters'), f'e2a-test-{uuid.uuid4().hex[:8]}'
    on_a_real_backend(lambda c: FirestoreIdempotencyStore(client, name, clock=c),
                      lambda c: FirestoreTransactionalStore(client, name, clock=c),
                      FirestoreIdempotencyStore(client, name).backend)


@pytest.mark.skipif(not os.getenv('COSMOS_EMULATOR_ENDPOINT'), reason='COSMOS_EMULATOR_ENDPOINT not set')
def test_e2a_061_on_cosmos(drop_cosmos_container):
    from azure.cosmos import CosmosClient, PartitionKey
    from e2a_adapters.azure import CosmosIdempotencyStore, CosmosTransactionalStore
    from test_cosmos import EMULATOR_KEY
    client = CosmosClient(os.environ['COSMOS_EMULATOR_ENDPOINT'], EMULATOR_KEY)
    database = client.create_database_if_not_exists('e2a-adapters-test')
    container = database.create_container(f'ports-{uuid.uuid4().hex[:8]}', PartitionKey('/pk'), default_ttl=-1)
    try:
        on_a_real_backend(lambda c: CosmosIdempotencyStore(container, clock=c),
                          lambda c: CosmosTransactionalStore(container, clock=c), CosmosIdempotencyStore(container).backend)
    finally:
        drop_cosmos_container(database, container.id)


# ------------------------------------------------------------------ FIFO queues and partitions (E2A-071)
@pytest.fixture
def sqs(monkeypatch):
    for name in ('AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY'):
        monkeypatch.setenv(name, 'testing')
    with mock_aws():
        client = boto3.client('sqs', region_name='us-east-1')
        for name in ('orders.fifo', 'orders-dlq.fifo'):
            client.create_queue(QueueName=name, Attributes={'FifoQueue': 'true'})
        client.create_queue(QueueName='plain')
        yield client


def test_e2a_071_a_fifo_queue_keeps_the_group_and_drops_the_duplicate(sqs):
    broker, attributes = SQSBroker(sqs), {'tenant_id': 't', 'message_group_id': 'g1', 'message_deduplication_id': 'd1'}
    for _ in range(2):
        broker.publish('orders.fifo', {'n': 1}, attributes)
    [message] = broker.receive('orders.fifo')
    assert message.body == {'n': 1} and message.attributes == {'tenant_id': 't', 'message_group_id': 'g1'}
    with pytest.raises(ValueError, match='message_group_id'):
        broker.publish('orders.fifo', {'n': 2}, {'tenant_id': 't'})


def test_e2a_071_the_dead_letters_of_a_fifo_queue(sqs):
    broker = SQSBroker(sqs)
    broker.publish('orders.fifo', {'n': 1}, {'message_group_id': 'g1', 'message_deduplication_id': 'd1'})
    [message] = broker.receive('orders.fifo')
    broker.dead_letter('orders.fifo', message, 'cannot be posted')
    [dead] = broker.receive_dead_letters('orders.fifo')
    assert dead.body == {'n': 1} and dead.attributes['message_group_id'] == 'g1'
    assert dead.attributes['dead_letter_reason'] == 'cannot be posted'
    broker.ack_dead_letter('orders.fifo', dead)
    assert broker.receive_dead_letters('orders.fifo') == [] == broker.receive('orders.fifo')

    batch = SQSLambdaBatch({'Records': [{
        'eventSource': 'aws:sqs', 'eventSourceARN': 'arn:aws:sqs:us-east-1:1:orders.fifo', 'messageId': 'm-7',
        'receiptHandle': 'r', 'body': '{"n": 7}', 'attributes': {'MessageGroupId': 'g7', 'ApproximateReceiveCount': '1'}}]}, sqs)
    [pushed] = batch.receive(batch.source)
    batch.dead_letter(batch.source, pushed, 'bad')
    assert broker.receive_dead_letters('orders.fifo')[0].attributes['message_group_id'] == 'g7'


class Recording:
    def __init__(self): self.calls = []

    def publish(self, **kw): return self.calls.append(kw) or {'MessageId': 'm'}

    send_message = publish

    def get_queue_url(self, QueueName): return {'QueueUrl': QueueName}


def test_e2a_071_a_group_goes_to_a_standard_queue_only_when_it_is_given():
    client = Recording()
    SQSBroker(client).publish('plain', {}, {'tenant_id': 't'})
    SQSBroker(client).publish('plain', {}, {'message_group_id': 'tenant-t'})
    assert 'MessageGroupId' not in client.calls[0] and client.calls[1]['MessageGroupId'] == 'tenant-t'


@pytest.mark.parametrize('partition', ['aws', 'aws-us-gov', 'aws-cn'])
def test_e2a_071_a_topic_of_every_partition_is_a_topic(partition):
    topics, queues, arn = Recording(), Recording(), f'arn:{partition}:sns:some-region-1:123456789012:orders'
    broker = SQSBroker(queues, topics)
    broker.publish(arn, {'n': 1})
    broker.publish(arn + '.fifo', {'n': 2}, {'message_group_id': 'g', 'message_deduplication_id': 'd'})
    assert [c['TopicArn'] for c in topics.calls] == [arn, arn + '.fifo'] and queues.calls == []
    assert (topics.calls[1]['MessageGroupId'], topics.calls[1]['MessageDeduplicationId']) == ('g', 'd')
    assert json.loads(topics.calls[0]['Message']) == {'n': 1}
