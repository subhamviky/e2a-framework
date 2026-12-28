"""e2a-adapters 1.17.0: the reason and the expiry of a decision, and whole chat turns in one Firestore entry."""
import os
import uuid

import boto3
import pytest
from moto import mock_aws

from e2a.conversation import ConversationMessage, EvidenceRef
from e2a.port_contract import check_checkpoint_reason, check_conversation_turns
from e2a_adapters.aws import DynamoDBCheckpointStore
from e2a_adapters.cas import CasCheckpointStore, InMemoryCasBackend
from e2a_adapters.gcp import conversation as stored

from test_v1150 import SCHEMA


def hide(text): return text.replace('secret', '***')


TURN = ({'role': 'user', 'content': 'the secret'}, {'role': 'assistant', 'content': 'ok'})


def test_the_checkpoint_stores_keep_the_reason(monkeypatch):
    monkeypatch.setenv('AWS_ACCESS_KEY_ID', 'testing')
    monkeypatch.setenv('AWS_SECRET_ACCESS_KEY', 'testing')
    with mock_aws():
        client = boto3.client('dynamodb', region_name='us-east-1')
        client.create_table(TableName='state', **SCHEMA)
        assert len(check_checkpoint_reason(
            lambda clock: DynamoDBCheckpointStore(client=client, table_name='state', clock=clock))) == 4
    assert len(check_checkpoint_reason(lambda clock: CasCheckpointStore(InMemoryCasBackend(), clock))) == 4


def test_a_turn_is_written_redacted_and_read_back():
    clean, payload = stored._encode(ConversationMessage('m', '', (EvidenceRef('a', '1'),), None, TURN, 'DONE'), hide)
    assert b'secret' not in payload and stored._decode(payload) == clean and clean.turn[0]['content'] == 'the ***'


def test_an_entry_without_a_turn_is_stored_as_before():
    _, payload = stored._encode(ConversationMessage('m', 'text'), hide)
    assert payload == b'{"message_id": "m", "text": "text", "evidence": [], "workflow": null}'
    assert stored._decode(payload) == ConversationMessage('m', 'text')


def test_a_turn_may_be_larger_than_a_text_but_not_without_limit():
    def entry(size): return ConversationMessage('m', '', turn=(TURN[0], {'role': 'assistant', 'content': 'x' * size}))
    stored._encode(entry(200_000), hide)
    for message in (entry(300_000), ConversationMessage('m', 'x' * 20_000), ConversationMessage('m', '', status='odd')):
        with pytest.raises(ValueError):
            stored._encode(message, hide)


@pytest.mark.skipif(not os.getenv('FIRESTORE_EMULATOR_HOST'), reason='FIRESTORE_EMULATOR_HOST not set')
def test_turns_and_reasons_on_firestore():
    from google.cloud import firestore
    from e2a_adapters.gcp import FirestoreCheckpointStore, FirestoreConversationStore
    client, name = firestore.Client(project='demo-e2a-adapters'), f'e2a-test-{uuid.uuid4().hex[:8]}'
    assert len(check_conversation_turns(lambda c: FirestoreConversationStore(
        client, name, retention_seconds=3600, redact=hide))) == 5
    assert len(check_checkpoint_reason(lambda c: FirestoreCheckpointStore(client, name + '-c', clock=c))) == 4


@pytest.mark.skipif(not os.getenv('COSMOS_EMULATOR_ENDPOINT'), reason='COSMOS_EMULATOR_ENDPOINT not set')
def test_reasons_on_cosmos(drop_cosmos_container):
    from azure.cosmos import CosmosClient, PartitionKey
    from e2a_adapters.azure import CosmosCheckpointStore
    from test_cosmos import EMULATOR_KEY
    client = CosmosClient(os.environ['COSMOS_EMULATOR_ENDPOINT'], EMULATOR_KEY)
    database = client.create_database_if_not_exists('e2a-adapters-test')
    container = database.create_container(f'ports-{uuid.uuid4().hex[:8]}', PartitionKey('/pk'), default_ttl=-1)
    try:
        assert len(check_checkpoint_reason(lambda c: CosmosCheckpointStore(container, clock=c))) == 4
    finally:
        drop_cosmos_container(database, container.id)
