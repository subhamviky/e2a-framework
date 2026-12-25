"""e2a-adapters 1.15.0: a boto3 Table keeps its own account, and a repeated request keeps its one approval task."""
import os
import uuid

import boto3
import pytest
from botocore.config import Config
from botocore.credentials import DeferredRefreshableCredentials
from moto import mock_aws

from e2a.port_contract import check_checkpoint_repeat
from e2a_adapters.aws import (DynamoDBCheckpointStore, DynamoDBIdempotencyStore, DynamoDBLease,
                              DynamoDBTransactionalStore)
from e2a_adapters.cas import CasCheckpointStore, InMemoryCasBackend

SCHEMA = {'BillingMode': 'PAY_PER_REQUEST',
          'KeySchema': [{'AttributeName': 'pk', 'KeyType': 'HASH'}, {'AttributeName': 'sk', 'KeyType': 'RANGE'}],
          'AttributeDefinitions': [{'AttributeName': n, 'AttributeType': 'S'} for n in ('pk', 'sk')]}


@pytest.fixture
def accounts(monkeypatch):
    """A table named `state` in the default account and one in account 222222222222, behind an assumed role."""
    monkeypatch.setenv('AWS_ACCESS_KEY_ID', 'testing')
    monkeypatch.setenv('AWS_SECRET_ACCESS_KEY', 'testing')
    monkeypatch.delenv('AWS_SESSION_TOKEN', raising=False)
    with mock_aws():
        role = boto3.client('sts', region_name='us-east-1').assume_role(
            RoleArn='arn:aws:iam::222222222222:role/tenant', RoleSessionName='e2a-test')['Credentials']
        other = boto3.Session(role['AccessKeyId'], role['SecretAccessKey'], role['SessionToken'], region_name='us-east-1')
        default = boto3.client('dynamodb', region_name='us-east-1')
        default.create_table(TableName='state', **SCHEMA)
        settings = Config(read_timeout=7, retries={'max_attempts': 2})
        yield default, other, other.resource('dynamodb', config=settings).create_table(TableName='state', **SCHEMA)


def test_e2a_049_a_table_of_another_account_is_used_there(accounts):
    default, other, table = accounts
    assert '222222222222' in table.table_arn
    assert DynamoDBIdempotencyStore(table).claim('k', tenant_id='t').status.value == 'CLAIMED'
    assert DynamoDBTransactionalStore(table).put_if_version('r', {'v': 1}, None).committed
    assert DynamoDBLease(table).acquire('l', 30)
    DynamoDBCheckpointStore(table).save({'checkpoint_id': 'c', 'tenant_id': 't'})
    assert len(other.client('dynamodb').scan(TableName='state')['Items']) == 4
    assert default.scan(TableName='state')['Items'] == []


def test_e2a_049_the_credentials_go_on_refreshing_and_the_settings_stay(accounts):
    table = accounts[2]
    client, theirs = DynamoDBLease(table).client, table.meta.client
    assert client._request_signer._credentials is theirs._request_signer._credentials
    assert client.meta.config.read_timeout == 7 and client.meta.config.retries == theirs.meta.config.retries
    assert (client.meta.region_name, client.meta.endpoint_url) == ('us-east-1', theirs.meta.endpoint_url)

    issued = []

    def refresh():
        issued.append(1)
        return {'access_key': f'AKIA{len(issued)}', 'secret_key': 's', 'token': 't', 'expiry_time': '2999-01-01T00:00:00Z'}
    assumed = boto3.Session(region_name='us-east-1')
    assumed._session._credentials = DeferredRefreshableCredentials(refresh, 'assume-role')
    client = DynamoDBLease(assumed.resource('dynamodb').Table('state')).client
    assert client._request_signer._credentials is assumed._session._credentials      # not a copy of today's keys
    assert issued == []                                                              # and nothing is fetched yet


def test_e2a_013_the_checkpoint_stores_create_and_never_replace(accounts):
    client = accounts[0]
    # moto is not atomic: the race runs on the emulators below
    assert len(check_checkpoint_repeat(
        lambda clock: DynamoDBCheckpointStore(client=client, table_name='state', clock=clock), race=1)) == 4
    assert len(check_checkpoint_repeat(lambda clock: CasCheckpointStore(InMemoryCasBackend(), clock))) == 5


def test_e2a_013_a_lost_response_is_not_a_second_save(accounts):
    class SendsTwice:
        def __init__(self, client): self.client = client
        def __getattr__(self, name): return getattr(self.client, name)
        def put_item(self, **kwargs):                   # the first answer was lost, so the SDK sends it again
            self.client.put_item(**kwargs)
            return self.client.put_item(**kwargs)
    store = DynamoDBCheckpointStore(client=SendsTwice(accounts[0]), table_name='state')
    assert store.save({'checkpoint_id': 'c', 'tenant_id': 't', 'status': 'PENDING'}) is True


@pytest.mark.skipif(not os.getenv('DYNAMODB_LOCAL_ENDPOINT'), reason='DYNAMODB_LOCAL_ENDPOINT not set')
def test_e2a_013_on_dynamodb_local():
    client = boto3.client('dynamodb', region_name='eu-west-1', endpoint_url=os.environ['DYNAMODB_LOCAL_ENDPOINT'],
                          aws_access_key_id='local', aws_secret_access_key='local')
    name = f'e2a-{uuid.uuid4().hex[:8]}'
    client.create_table(TableName=name, **SCHEMA)
    try:
        assert len(check_checkpoint_repeat(lambda c: DynamoDBCheckpointStore(client=client, table_name=name, clock=c))) == 5
    finally:
        client.delete_table(TableName=name)


@pytest.mark.skipif(not os.getenv('FIRESTORE_EMULATOR_HOST'), reason='FIRESTORE_EMULATOR_HOST not set')
def test_e2a_013_on_firestore():
    from google.cloud import firestore
    from e2a_adapters.gcp import FirestoreCheckpointStore
    client, name = firestore.Client(project='demo-e2a-adapters'), f'e2a-test-{uuid.uuid4().hex[:8]}'
    assert len(check_checkpoint_repeat(lambda c: FirestoreCheckpointStore(client, name, clock=c))) == 5


@pytest.mark.skipif(not os.getenv('COSMOS_EMULATOR_ENDPOINT'), reason='COSMOS_EMULATOR_ENDPOINT not set')
def test_e2a_013_on_cosmos(drop_cosmos_container):
    from azure.cosmos import CosmosClient, PartitionKey
    from e2a_adapters.azure import CosmosCheckpointStore
    from test_cosmos import EMULATOR_KEY
    client = CosmosClient(os.environ['COSMOS_EMULATOR_ENDPOINT'], EMULATOR_KEY)
    database = client.create_database_if_not_exists('e2a-adapters-test')
    container = database.create_container(f'ports-{uuid.uuid4().hex[:8]}', PartitionKey('/pk'), default_ttl=-1)
    try:
        assert len(check_checkpoint_repeat(lambda c: CosmosCheckpointStore(container, clock=c))) == 5
    finally:
        drop_cosmos_container(database, container.id)
