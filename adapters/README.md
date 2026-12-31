# e2a-adapters

E2A's ports on the clouds' infrastructure (design notes D-02, D-03, MP-05). Each adapter passes
E2A's port contract kit (`e2a.port_contract`), the same suite as the in-memory reference adapters;
each broker passes its messaging suite. No AI vendor SDK is imported here: AI services live in
the provider layer (`e2a-managed-providers`).

## Cloud profiles (since 1.7.0)

An application chooses its cloud by naming a profile; every adapter is built from configuration
(`from_config`), so nothing is constructed by hand:

```python
from e2a import bindings_from_profile
bindings = bindings_from_profile("aws", verify=True)      # or "gcp", "azure"; or E2A_PROVIDER_PROFILE
config = bindings.config()     # idempotency_store, checkpoint_store, transactional_store, lease,
                               # message_broker, outbox_store (1.7.1), credential_provider, identity_resolver
```

| Profile | Stores | Messaging | Tool credentials | Identity claims |
|---|---|---|---|---|
| `aws` | DynamoDB | SQS / SNS (`SQSBroker`) | Secrets Manager | Cognito |
| `gcp` | Firestore | Pub/Sub (`PubSubBroker`) | Secret Manager | Identity Platform |
| `azure` | Cosmos DB | Service Bus (`ServiceBusBroker`) | Key Vault | Entra ID |

Every setting is a registered key with an environment variable (`AWS_REGION`, `DYNAMODB_IDEMPOTENCY_TABLE`,
`GOOGLE_CLOUD_PROJECT`, `COSMOS_ENDPOINT`, `SERVICEBUS_NAMESPACE`, `KEYVAULT_URL`, ...; `python -c
"from e2a import config_reference_markdown; import e2a_adapters; print(config_reference_markdown())"`).
Credentials come from the platform identity; the connection string and account key keys exist for
the emulators. A provider profile in `e2a-managed-providers` extends the profile of its cloud.

Clients are created on first use, so a profile binds and verifies without credentials or network.

## Adapters

| Backend | Install | Adapters |
|---|---|---|
| AWS DynamoDB | `e2a-adapters[aws]` | `DynamoDBIdempotencyStore`, `DynamoDBTransactionalStore`, `DynamoDBLease`, `DynamoDBCheckpointStore` |
| GCP Firestore (since 1.5.0) | `e2a-adapters[gcp]` | `FirestoreIdempotencyStore`, `FirestoreTransactionalStore`, `FirestoreLease`, `FirestoreCheckpointStore` |
| Azure Cosmos DB, NoSQL API (since 1.5.0) | `e2a-adapters[azure]` | `CosmosIdempotencyStore`, `CosmosTransactionalStore`, `CosmosLease`, `CosmosCheckpointStore` |
| Amazon SQS / SNS (since 1.7.0) | `e2a-adapters[aws]` | `SQSBroker`: queues, SNS topics, a `<queue>-dlq` dead-letter queue; [FIFO queues](#sqs-fifo-queues) since 1.16.0 |
| Google Pub/Sub (since 1.7.0) | `e2a-adapters[gcp]` | `PubSubBroker`: topics and subscriptions, a `<subscription>-dlq` topic and subscription |
| Azure Service Bus (since 1.7.0) | `e2a-adapters[azure]` | `ServiceBusBroker`: queues, topic subscriptions, the native dead-letter subqueue |
| Secret stores (since 1.7.0) | per cloud | `SecretsManagerCredentialProvider`, `SecretManagerCredentialProvider`, `KeyVaultCredentialProvider`: tool auth headers from `secret_headers` |
| Pub/Sub push (since 1.10.0) | `e2a-adapters[gcp]` | `PubSubPushDelivery`: one Pub/Sub push request as a broker, for a service that scales to zero |
| Lambda SQS batches (since 1.7.2) | `e2a-adapters[aws]` | `SQSLambdaBatch`: one Lambda-pushed SQS batch as a broker; `batch_item_failures()` is the Lambda response |
| Outbox stores (since 1.7.1) | per cloud | `DynamoDBOutboxStore` (`transact_item` for your TransactWriteItems), `FirestoreOutboxStore` (`add(..., transaction=)`), `CosmosOutboxStore` (`batch_operation` for your transactional batch, in the business document's partition) |
| A row and its events in one commit (since 1.7.3) | per cloud | `DynamoDBTransactionalStore`, `FirestoreTransactionalStore`, `CosmosTransactionalStore`: `put_if_version(key, value, version, outbox=[records])` writes the row and the outbox records in one TransactWriteItems, WriteBatch or transactional batch; `from_config` builds the matching outbox store |
| Verified claims at ingress (since 1.7.4) | – | `e2a_adapters.ingress.verified_claims(source, event=, headers=)`: `aws_http_api` (the JWT authorizer's claims in the Lambda event), `gcp_api_gateway` (`X-Apigateway-Api-Userinfo`), `azure_container_apps` (`X-MS-CLIENT-PRINCIPAL`, mapped claim names aliased back to `tid`, `oid`, `roles`); each cloud profile sets `identity_source` |
| Identity presets (since 1.7.0) | – | `e2a_adapters.identity.PRESETS`: the claim maps of Cognito, Entra ID and Identity Platform; `google_id_token` for Cloud Run since 1.11.0 |
| Outbound workload identity (since 1.8.0) | – | `e2a_adapters.workload`: the service's own token for Google Cloud, AWS and Azure, sent to the targets that you allow |
| Conversations (since 1.13.0) | `e2a-adapters[gcp]` | `FirestoreConversationStore`, see [below](#firestore-conversation-history) |

Firestore and Cosmos DB share one implementation of the ports, `e2a_adapters.cas`. It works over any document store that can create-if-absent and replace-if-unchanged (an update time, an ETag), and each database supplies only a small `CasBackend`. PostgreSQL would be a third backend.

## Install

Install the core and adapter source from the same verified E2A Git tag. For v1.29.0, the core package is 1.29.0 and the adapter package is still 1.17.0. See the [current compatibility guide](../docs/adaptive-compatibility.md) before changing a consumer's pins:

```bash
pip install "e2a-framework @ git+https://github.com/subhamviky/e2a-framework.git@v1.29.0" \
            "e2a-adapters[aws] @ git+https://github.com/subhamviky/e2a-framework.git@v1.29.0#subdirectory=adapters"
```

Poetry:

```toml
"e2a-framework" = { git = "https://github.com/subhamviky/e2a-framework.git", tag = "v1.29.0" }
"e2a-adapters" = { git = "https://github.com/subhamviky/e2a-framework.git", tag = "v1.29.0", subdirectory = "adapters", extras = ["aws"] }
```

## DynamoDB

```python
import boto3
from e2a_adapters.aws import DynamoDBIdempotencyStore, DynamoDBLease

table = boto3.resource('dynamodb').Table('my-service')       # the application's own table
store = DynamoDBIdempotencyStore(table)
lease = DynamoDBLease(table)
config = {'idempotency_store': store}                         # what BaseWorkflow claims with
```

- **The table:** any table whose partition and sort keys are strings, by default `pk` / `sk` (`partition_key=`, `sort_key=`).
  - E2A's items live under their own partitions: `E2A#IDEM#<tenant>#<key>`, `E2A#ROW#<collection>#<key>`, `E2A#LEASE#<key>` and `E2A#CKPT#<id>`. The prefix is `prefix=`. [Names that contain `#`](#names-that-contain-) have their own form.
  - There is one partition per key, so E2A never makes a hot partition.
- **The account:** the adapter uses the credentials, region, endpoint and settings of the `Table` you pass, also from an assumed role, whose credentials keep refreshing (since 1.15.0; before, the default credentials).
- **Atomicity:** every state change is one write with a condition expression.
  - Only `ConditionalCheckFailedException` means "another writer got there first".
  - Any other error (throttling, access, a missing table) is raised.
- **Time:** wall-clock epoch seconds (`clock=`, injectable for tests).
  - Correctness uses explicit fields (`lease_until`, `expires_at`).
  - Enable DynamoDB TTL on the `ttl` attribute (`ttl_attribute=`) for garbage collection only.
- **Values** are stored as JSON, so they round-trip exactly. Over 350 KB they are refused with a `ValueError`.
- **IAM:** `dynamodb:GetItem`, `dynamodb:PutItem` (checkpoints), `dynamodb:UpdateItem`, `dynamodb:DeleteItem` (`DynamoDBTransactionalStore.delete` only) on the table.

Terraform for the TTL:

```hcl
resource "aws_dynamodb_table" "app" {
  # ...
  ttl {
    attribute_name = "ttl"
    enabled        = true
  }
}
```

## SQS FIFO queues

For a queue or topic whose name ends in `.fifo`, give the message group as an attribute (since 1.16.0):

```python
broker.publish('orders.fifo', body, {'tenant_id': 't1', 'idempotency_key': 'k1',
                                     'message_group_id': 'order-7', 'message_deduplication_id': 'k1'})
```

- An outbox record can carry both in its `attributes`. `message_deduplication_id` may be left out when the queue deduplicates by content.
- Without a group the message is refused with a `ValueError`. On a standard queue the group is optional and means fair treatment.
- The dead letters of `orders.fifo` are in `orders-dlq.fifo`, in the group they came from. Create that queue too.
- SNS topics are recognised in every AWS partition, such as `arn:aws-us-gov:sns:...`.

## Names that contain `#`

This holds for DynamoDB, Firestore and Cosmos DB, since 1.16.0. A stored key joins the tenant (or the table) and the key with `#`. For a tenant `acme#west` that text could be the same as another tenant's, so such names have a form of their own:

| Name | Claim | Row |
|---|---|---|
| without `#` (unchanged) | `IDEM#<tenant>#<key>` | `ROW#<table>#<key>` |
| with `#` | `IDEM2#<tenant>#<key>` | `ROW2#<table>#<key>`, the name with `%` as `%25` and `#` as `%23` |

A record that an earlier version stored for a name with `#` cannot be told apart from another name's record. It is not shown and nothing runs again:

- **Claims:** `claim()` answers `RECOVERY_REQUIRED` until the record expires. After checking what really happened, a reconciler takes over with `recover=True` when the old record was unknown, retryable, or in progress with an expired lease. A finished record is not taken over: move it.
- **Rows:** every call raises `e2a_adapters.RecoveryRequired`.
- **To move a record:** write it under the new key (on DynamoDB with the sort key `idem2` or `row2`) and delete the old one, or, if it belongs to the name without `#`, set its field `key_scope` to that name.
- Do not run versions before and after 1.16.0 side by side if you have such names.

## Firestore

```python
from google.cloud import firestore
from e2a_adapters.gcp import FirestoreIdempotencyStore, FirestoreTransactionalStore

client = firestore.Client()                                  # Firestore in Native mode
store = FirestoreIdempotencyStore(client)                    # documents in the collection "e2a"
rows = FirestoreTransactionalStore(client, collection="e2a")
```

- **Writes:** every change is `create()`, or `update()` with a `last_update_time` precondition.
  - Lost races are AlreadyExists, FailedPrecondition, NotFound on a precondition write, and ABORTED (contention: nothing was written). After one, the port reads again and re-decides.
  - Every other error is raised.
- **Documents:**
  - document ids are the key with `/` escaped, prefixed `e2a-`;
  - values are JSON strings;
  - the limit is 900 KB.
- **TTL:** the `ttl` field is a timestamp. A TTL policy on it is garbage collection only (Terraform: `google_firestore_field` with `ttl_config {}` on collection `e2a`, field `ttl`).
- **IAM:** `roles/datastore.user` for the service account.

## Cosmos DB

```python
from azure.cosmos import CosmosClient
from azure.identity import DefaultAzureCredential
from e2a_adapters.azure import CosmosIdempotencyStore

container = CosmosClient(url, DefaultAzureCredential()).get_database_client("app").get_container_client("e2a")
store = CosmosIdempotencyStore(container)
```

- **The container:** its partition key path is `/pk`, and each item's partition key is its id, so one key is one logical partition. Enable TTL with `default_ttl = -1`: items without a `ttl` never expire, and claims set one.
- **Writes:** every change is `create_item()`, or `replace_item()` with the ETag that was read and `IfNotModified`.
  - Lost races are 409, 412, and NotFound on a replace.
  - Every other error is raised.
- **Item ids:** the key with `/ \ ? # %` percent-escaped (ids over 200 characters are hashed). The original key is kept in `e2a_key`.
- **Values:** JSON strings, up to 1.8 MB.
- **Consistency:** the default Session consistency gives a writer read-your-writes. Several instances need Strong consistency (single region) or Bounded Staleness, because the claim's decision reads what another instance wrote. A replace-if-unchanged still refuses a stale ETag either way.
- **Access:** the data-plane role "Cosmos DB Built-in Data Contributor".

## Tests

From the repository root, the core first (there is no package registry):

```bash
pip install . && pip install "./adapters[aws,gcp,azure,test]"
python -m pytest -q -rs adapters/tests
```

| Backend | Where the tests run | Variable that enables them |
|---|---|---|
| CAS engine | in memory, always | — |
| DynamoDB | moto, always, without the concurrent races (moto is not atomic under threads) | — |
| DynamoDB, whole kit | DynamoDB Local: `docker run -p 8000:8000 amazon/dynamodb-local` | `DYNAMODB_LOCAL_ENDPOINT=http://127.0.0.1:8000` |
| Firestore | `docker run -p 8085:8085 gcr.io/google.com/cloudsdktool/google-cloud-cli:emulators gcloud emulators firestore start --host-port=0.0.0.0:8085` | `FIRESTORE_EMULATOR_HOST=127.0.0.1:8085` |
| Cosmos DB | `docker run -p 8081:8081 mcr.microsoft.com/cosmosdb/linux/azure-cosmos-emulator@sha256:db53613dae19d0a3d5ad50688d14aa6e957af082dafea56b52e1bd3a6b3f1406` (pinned: a later `vnext-preview` fails the race tests) | `COSMOS_EMULATOR_ENDPOINT=http://127.0.0.1:8081` |
| SQS / SNS | moto, always | — |
| Pub/Sub | `docker run -p 8086:8086 gcr.io/google.com/cloudsdktool/google-cloud-cli:emulators gcloud beta emulators pubsub start --host-port=0.0.0.0:8086 --project=demo-e2a-adapters` | `PUBSUB_EMULATOR_HOST=127.0.0.1:8086` |
| Service Bus | the emulator and its database, as in [`ci.yml`](../.github/workflows/ci.yml) | `SERVICEBUS_CONNECTION_STRING` |

CI starts all five emulators.

## Firestore conversation history

Firestore conversation history was introduced in E2A v1.13.0. For a new install, use the GCP extra with the matching current core and adapter source tag documented above. The other GCP ports
load independently. The application supplies the Firestore client, trusted identity
and participant list. Resolve the subject and tenant at verified ingress. Generate a
fresh conversation ID on the server and never recycle it for another conversation.

```python
from e2a.conversation import ConversationMessage
from e2a_adapters.gcp import FirestoreConversationStore

store = FirestoreConversationStore(client, collection="e2a_conversations",
                                   retention_seconds=1800, redact=lambda text: "")
store.create(identity, conversation_id, participants={identity.subject})
history = store.compare_and_append(identity, conversation_id, 0,
                                   ConversationMessage(turn_id, ""))
```

The example discards text. For a chat with a workflow, use `e2a.run_turn()` instead of
appending yourself (core v1.27.0, adapters 1.17.0): it stores a whole turn in one entry, up
to 256 KiB, and takes two entries for each turn, so a conversation holds 64 turns.

Use only opaque IDs for evidence and workflow references.
The redactor applies to the text and to every text and number of a stored turn, not to references. Treat document keys and participant hashes as
pseudonymous. The application must enforce access to the underlying evidence again
on every turn. Workflow references are historical observations.

- The header key hashes the tenant and conversation ID. The header stores a hashed
  participant allowlist (up to 32, including the owner), an expiry, a generation
  and a version. Each immutable message occupies a separate generation-scoped
  document. The limits are 128 messages per conversation, 64 evidence references
  per message and 16 KiB per encoded payload. Start a fresh conversation at capacity.
- An append checks membership and expected version, then commits the new chunk
  and header update together with the Firestore update-time precondition. Competing
  writes raise `ConversationConflict`. Reads fetch all chunks by key in one bounded
  batch, reconstruct order and fail closed on missing chunks. Only the owner may
  delete, with the current version. Deletion removes the header and chunks atomically.
- Enable a Firestore TTL policy on the collection group's `ttl` timestamp for physical
  cleanup. Expiry is fixed at creation and enforced at access even if cleanup is
  delayed. Keep application clocks synchronized. No queries or composite indexes
  are required. Exempt payload, ACL and TTL fields from single-field indexing where
  appropriate. Restrict the server identity to required document reads, creates,
  updates and deletes. No TTL administration belongs in the runtime identity.
- Firestore commits do not include workflow dispatch. Persist a stable turn ID
  before dispatch, retain the workflow's business idempotency key, and reconcile
  ambiguous results against the authorized history and authoritative workflow
  store before retrying. A duplicate ID is a conflict. Never replay a financial
  effect based on an absent message. Keep this collection during rollback.

Run `python -m pytest -q adapters/tests/test_firestore.py` from the repository root
with `FIRESTORE_EMULATOR_HOST` pointing to the local emulator. No live cloud account
is required. This package adds no deployment or infrastructure changes.
