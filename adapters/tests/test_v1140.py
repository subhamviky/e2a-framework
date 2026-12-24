"""e2a-adapters 1.14.0: a credential goes only to its own server, an expired claim has one new owner, a bad
message does not stop its batch, and a message is settled only on the connection that delivered it."""
import json
from types import SimpleNamespace

import boto3
import pytest
from moto import mock_aws

from e2a import IdempotentConsumer
from e2a.core import ClaimStatus
from e2a_adapters.secrets import SecretHeaderProvider
from e2a_adapters.targets import best_target, target_matches
from e2a_adapters.workload import GoogleIdTokenCredentialProvider, WorkloadCredentialProvider

PARTNER = 'https://api.partner.example'


@pytest.mark.parametrize('target, address, same', [
    (PARTNER, PARTNER, True), (PARTNER, PARTNER + '/v1/pay?x=1', True), (PARTNER, 'HTTPS://API.partner.example:443/v1', True),
    (PARTNER + '/', PARTNER + '/v1', True), (PARTNER + '/v1', PARTNER + '/v1/pay', True), (PARTNER + '/v1', PARTNER + '/v1', True),
    (PARTNER, PARTNER + '.attacker.test/v1', False), (PARTNER, PARTNER + '@attacker.test/v1', False),
    (PARTNER, 'https://user@api.partner.example/v1', False), (PARTNER, 'http://api.partner.example/v1', False),
    (PARTNER, PARTNER + ':8443/v1', False), (PARTNER, PARTNER + '\\@attacker.test', False),
    (PARTNER, 'https://api.partner.example\t.attacker.test', False), (PARTNER + '/v1', PARTNER + '/v10', False),
    (PARTNER + '/v1', PARTNER + '/v1/../admin', False), (PARTNER + '/v1', PARTNER + '/v1/%2e%2e/admin', False),
    (PARTNER + '/v1', PARTNER, False), ('', PARTNER, False), (PARTNER, '', False), (PARTNER, None, False)])
def test_e2a_050_a_target_is_a_server_and_a_path_not_a_text_prefix(target, address, same):
    assert target_matches(target, address) is same


def test_e2a_050_neither_provider_sends_its_credential_to_a_look_alike():
    class Secrets(SecretHeaderProvider):
        def _build_client(self, config): return None
        def _fetch(self, secret): return secret.upper()
    secrets = Secrets({'secret_headers': [{'target': PARTNER, 'secret': 'wide'}, {'target': PARTNER + '/v1', 'secret': 'narrow'}]})
    assert secrets.headers(PARTNER + '/v1/pay') == {'Authorization': 'Bearer NARROW'}
    assert secrets.headers(PARTNER + '/v2') == {'Authorization': 'Bearer WIDE'}
    tokens = WorkloadCredentialProvider(SimpleNamespace(token=lambda scope: ('for-' + scope, 9e12)), {PARTNER: 'api://partner'})
    assert tokens.headers(PARTNER + '/v1') == {'Authorization': 'Bearer for-api://partner'}
    google = GoogleIdTokenCredentialProvider(SimpleNamespace(token=lambda scope: ('for-' + scope, 9e12)), {PARTNER: 'named'})
    for look_alike in (PARTNER + '.attacker.test/v1', PARTNER + '@attacker.test/v1'):
        assert secrets.headers(look_alike) == {} and tokens.headers(look_alike) == {}
        assert google.scope_for(look_alike) != 'named'
    assert best_target([PARTNER, PARTNER + '/v1'], PARTNER + '/v1/x') == PARTNER + '/v1'


@pytest.fixture
def table():
    with mock_aws():
        client = boto3.client('dynamodb', region_name='us-east-1')
        client.create_table(TableName='state', BillingMode='PAY_PER_REQUEST',
                            KeySchema=[{'AttributeName': 'pk', 'KeyType': 'HASH'}, {'AttributeName': 'sk', 'KeyType': 'RANGE'}],
                            AttributeDefinitions=[{'AttributeName': n, 'AttributeType': 'S'} for n in ('pk', 'sk')])
        yield client


def store(client, now):
    from e2a_adapters.aws import DynamoDBIdempotencyStore
    return DynamoDBIdempotencyStore(client=client, table_name='state', clock=lambda: now[0])


@pytest.mark.parametrize('unknown', [False, True])
def test_e2a_048_two_takeovers_with_one_owner_text_have_one_winner(table, unknown):
    now = [1000.0]
    first, second = store(table, now), store(table, now)
    first.claim('k', tenant_id='t', owner='corr-1', lease_seconds=10)
    if unknown:
        first.fail('k', retryable=False, outcome='UNKNOWN', tenant_id='t', owner='corr-1')
    now[0] += 60
    answers, read = [], first._read

    def read_then_lose(key):                       # the other worker takes over between read and write
        item = read(key)
        if not answers:
            answers.append(second.claim('k', tenant_id='t', owner='corr-1', lease_seconds=10, recover=True).status)
        return item
    first._read = read_then_lose
    now_first = first.claim('k', tenant_id='t', owner='corr-1', lease_seconds=20, recover=True).status
    assert (answers, now_first) == ([ClaimStatus.CLAIMED], ClaimStatus.IN_PROGRESS)


def test_e2a_047_one_bad_body_does_not_stop_the_batch(monkeypatch):
    from e2a_adapters.aws import SQSBroker
    from e2a_inmemory_adapters import InMemoryIdempotencyStore
    monkeypatch.setenv('AWS_DEFAULT_REGION', 'us-east-1')
    with mock_aws():
        sqs = boto3.client('sqs', region_name='us-east-1')
        for name in ('pay', 'pay-dlq'):
            url = sqs.create_queue(QueueName=name)['QueueUrl']
        url = sqs.get_queue_url(QueueName='pay')['QueueUrl']
        broker = SQSBroker(sqs)
        for n in range(2):
            broker.publish('pay', {'n': n}, {'tenant_id': 't', 'idempotency_key': f'k{n}'})
        for body in ('not json', '[1, 2]', '"text"'):
            sqs.send_message(QueueUrl=url, MessageBody=body)
        done = []

        class Pay(IdempotentConsumer):
            def _handle(self, message, config, tenant_id, idempotency_key):
                done.append(message.body['n'])
                return {'physical_success': True}
        report = Pay(broker, InMemoryIdempotencyStore(), 'pay').consume()
        assert sorted(done) == [0, 1] and (report['processed'], report['dead_lettered']) == (2, 3)
        raw = [m.body for m in broker.receive_dead_letters('pay')]
        assert {'_raw': 'not json'} in raw and len(raw) == 3


def test_e2a_047_the_other_brokers_read_bodies_in_the_same_way():
    from e2a_adapters._body import decode_body
    from e2a_adapters.azure.servicebus import ServiceBusBroker
    from e2a_adapters.gcp.pubsub import PubSubBroker
    for raw, body in ((b'{"a": 1}', {'a': 1}), (b'\xff', {'_raw': '\ufffd'}), (b'', {'_raw': ''}), ('[]', {'_raw': '[]'})):
        got, problem = decode_body(raw)
        assert got == body and bool(problem) is ('_raw' in body)
    received = [SimpleNamespace(message=SimpleNamespace(message_id=str(n), data=d, attributes={'k': 'v'}),
                                delivery_attempt=1, ack_id=str(n)) for n, d in enumerate((b'{"a": 1}', b'oops'))]
    pull = SimpleNamespace(pull=lambda **k: SimpleNamespace(received_messages=received),
                           subscription_path=lambda p, s: s)
    got = PubSubBroker._pull(SimpleNamespace(subscriber=pull, _sub=lambda s: s), 's', 10, 0)
    assert [m.body for m in got] == [{'a': 1}, {'_raw': 'oops'}] and got[1].attributes['e2a_body_error']
    bus = SimpleNamespace(message_id='1', body=[b'oops'], application_properties={}, dead_letter_reason=None, delivery_count=1)
    assert ServiceBusBroker(client=object())._convert(bus, 'q', None).body == {'_raw': 'oops'}


class Receiver:
    def __init__(self, name): self.name, self.closed, self.settled, self.inbox = name, False, [], []
    def receive_messages(self, **k): got, self.inbox = self.inbox, []; return got
    def close(self): self.closed = True
    def complete_message(self, m): self.settled.append(('complete', m.message_id))
    def abandon_message(self, m): self.settled.append(('abandon', m.message_id))
    def dead_letter_message(self, m, **k): self.settled.append(('dead', m.message_id))


def test_e2a_052_a_message_is_settled_only_where_it_was_delivered(caplog):
    from e2a_adapters.azure.servicebus import ServiceBusBroker
    made = []

    def receiver(queue_name, sub_queue=None):
        r = Receiver(queue_name)
        r.inbox = [SimpleNamespace(message_id=f'{queue_name}-{len(made)}', body=[json.dumps({'n': 1}).encode()],
                                   application_properties={}, dead_letter_reason=None, delivery_count=1)]
        made.append(r)
        return r
    broker = ServiceBusBroker(client=SimpleNamespace(get_queue_receiver=receiver), max_receivers=2)
    [old] = broker.receive('pay')
    for other in ('a', 'b'):
        broker.receive(other)                                          # pay's receiver is closed
    assert made[0].closed
    [new] = broker.receive('pay')
    for settle in (lambda: broker.ack('pay', old), lambda: broker.nack('pay', old), lambda: broker.dead_letter('pay', old, 'x')):
        settle()
    assert all(r.settled == [] for r in made) and 'was not settled' in caplog.text
    broker.ack('pay', new)
    assert [r.settled for r in made if r.settled] == [[('complete', new.id)]]
