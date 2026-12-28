"""The E2A ports over any document store with optimistic concurrency (design note D-03).

Firestore (a document's ``update_time``) and Cosmos DB (an item's ETag) offer the same
primitive: read a document with a version token, then write it only if the token is unchanged.
So the four ports are written ONCE here, over a ``CasBackend``, and each database supplies a
thin backend. Every state change is a create-if-absent or a replace-if-unchanged; a lost race
makes the port read again and re-decide, never overwrite.

    CasIdempotencyStore   BaseIdempotencyStore
    CasTransactionalStore BaseTransactionalStore
    CasLease              BaseDistributedLock
    CasCheckpointStore    BaseCheckpointStore

A backend stores flat documents of JSON scalars (str, int, float) under a string key; values
and results are JSON strings inside them, so they round-trip exactly.
"""
import json
import threading
import time
import uuid
from abc import ABC, abstractmethod
from typing import Any, Callable, Dict, Optional, Tuple

from e2a import (BaseCheckpointStore, BaseDistributedLock, BaseIdempotencyStore, BaseTransactionalStore,
                 ClaimResult, ClaimStatus, CommitResult, LeaseHandle, PhysicalOutcome)

from ._keys import may_be_ours, row_in_doubt, scope_mark, scoped_key

__all__ = ['CasBackend', 'InMemoryCasBackend', 'CasIdempotencyStore', 'CasTransactionalStore', 'CasLease',
           'CasCheckpointStore']

_MAX_ATTEMPTS = 16                 # re-reads after lost races before giving up (a live-lock guard)


class CasBackend(ABC):
    """A key -> document store with optimistic concurrency. Only a LOST RACE returns False;
    every other error (permissions, quota, a missing database) is raised."""

    max_value_bytes = 900_000

    @abstractmethod
    def get(self, key: str) -> Optional[Tuple[Dict[str, Any], Any]]:
        """(document, version token), or None. A strongly consistent read."""

    @abstractmethod
    def create(self, key: str, doc: Dict[str, Any], ttl_at: Optional[float] = None) -> bool:
        """Write only if absent; False if the key exists."""

    @abstractmethod
    def replace(self, key: str, doc: Dict[str, Any], token: Any, ttl_at: Optional[float] = None) -> bool:
        """Replace the whole document only if it is still at ``token``; False otherwise (changed
        or deleted). Fields not in ``doc`` are removed; ``ttl_at`` None removes the TTL."""

    @abstractmethod
    def delete(self, key: str) -> bool:
        """Delete; False if there was nothing to delete."""

    def commit(self, key: str, doc: Dict[str, Any], token: Any, outbox, records) -> bool:
        """v1.7.3: write the document (create when ``token`` is None, else replace at ``token``)
        AND add each outbox record through ``outbox``, in ONE atomic write: all of it or none.
        False on a lost race. A backend that cannot do this does not override it."""
        raise NotImplementedError(f'{type(self).__name__} cannot commit outbox records with a row')

    def dump(self, value: Any) -> str:
        text = json.dumps(value, separators=(',', ':'), ensure_ascii=False)
        size = len(text.encode('utf-8'))
        if size > self.max_value_bytes:
            raise ValueError(f'value of {size} bytes exceeds {self.max_value_bytes} for {type(self).__name__}; '
                             'store it elsewhere and keep a reference')
        return text


class InMemoryCasBackend(CasBackend):
    """The CasBackend contract in memory: for the engine's own tests and as a reference."""

    def __init__(self):
        self._lock, self._docs = threading.Lock(), {}

    def get(self, key):
        with self._lock:
            found = self._docs.get(key)
            return (dict(found[0]), found[1]) if found else None

    def create(self, key, doc, ttl_at=None):
        with self._lock:
            if key in self._docs:
                return False
            self._docs[key] = (dict(doc), uuid.uuid4().hex)
            return True

    def replace(self, key, doc, token, ttl_at=None):
        with self._lock:
            if key not in self._docs or self._docs[key][1] != token:
                return False
            self._docs[key] = (dict(doc), uuid.uuid4().hex)
            return True

    def delete(self, key):
        with self._lock:
            return self._docs.pop(key, None) is not None

    def commit(self, key, doc, token, outbox, records):
        with self._lock:                                   # the outbox writes under the row's lock
            if (key in self._docs) if token is None else (key not in self._docs or self._docs[key][1] != token):
                return False
            self._docs[key] = (dict(doc), uuid.uuid4().hex)
            for record in records:
                outbox.add(dict(record))
            return True


def _write(backend: CasBackend, key: str, current, doc: Dict, ttl_at: Optional[float] = None,
           outbox=None, records=()) -> bool:
    """Create when there was no document, else replace at the token that was read; with the outbox
    records in the same atomic write, if there are any. True when THIS write was applied.

    v1.13.1 (E2A-036): the document carries a write id that is new for each call. A cloud SDK sends a
    write again when its response was lost; the second attempt then loses to the first. If the stored
    document has this call's id, the write was applied and the race was not lost."""
    doc = {**doc, 'write_id': uuid.uuid4().hex}
    token = current[1] if current else None
    if records:
        done = backend.commit(key, doc, token, outbox, records)
    elif current is None:
        done = backend.create(key, doc, ttl_at)
    else:
        done = backend.replace(key, doc, token, ttl_at)
    if done:
        return True
    stored = backend.get(key)
    return bool(stored) and stored[0].get('write_id') == doc['write_id']


def _exhausted(what: str):
    return RuntimeError(f'{what} kept losing to concurrent writers')


# ------------------------------------------------------------ idempotency
class CasIdempotencyStore(BaseIdempotencyStore):
    """BaseIdempotencyStore's state machine on one document per (tenant, key).

    v1.16.0 (E2A-061): a tenant whose name contains '#' has a key form of its own. If only a record in
    the old form exists for it, claim() answers RECOVERY_REQUIRED (see e2a_adapters._keys)."""
    capabilities = frozenset({'idempotency_store'})

    def __init__(self, backend: CasBackend, clock: Callable[[], float] = time.time):
        self.backend, self.clock = backend, clock

    @staticmethod
    def _k(key: str, kw: Dict) -> str:
        return '#'.join(scoped_key('IDEM', kw.get('tenant_id') or '-', key)[:2])

    def _in_doubt(self, key, kw, now: float, recover: bool = False) -> bool:
        """A record in the old form that may be this tenant's. A reconciler may take over what it could
        take over before: an UNKNOWN or retryable record, or one whose lease has expired."""
        rest = scoped_key('IDEM', kw.get('tenant_id') or '-', key)[2]
        found = self.backend.get(f'IDEM#{rest}') if rest else None
        old = found[0] if found else None
        if not may_be_ours(old, bool(old) and old.get('expires_at') is not None and now >= old['expires_at']):
            return False
        free = old.get('state') in ('UNKNOWN', 'FAILED_RETRYABLE') or (
            old.get('state') == 'IN_PROGRESS' and now >= float(old.get('lease_until') or 0))
        return not (recover and free)

    def claim(self, idempotency_key, config=None, **kw) -> ClaimResult:
        k, b = self._k(idempotency_key, kw), self.backend
        owner = kw.get('owner') or str(uuid.uuid4())
        lease, ttl, fp = float(kw.get('lease_seconds') or 300), kw.get('ttl_seconds'), kw.get('fingerprint')
        for _ in range(_MAX_ATTEMPTS):
            now = self.clock()
            fresh = {'state': 'IN_PROGRESS', 'owner': owner, 'lease_until': now + lease,
                     **scope_mark(kw.get('tenant_id') or '-', idempotency_key)}
            if fp is not None:
                fresh['fp'] = fp
            ttl_at = (now + float(ttl)) if ttl else None
            if ttl_at is not None:
                fresh['expires_at'] = ttl_at
            current = b.get(k)
            r = current[0] if current else None
            if r is None and self._in_doubt(idempotency_key, kw, now, bool(kw.get('recover'))):
                return ClaimResult(ClaimStatus.RECOVERY_REQUIRED)
            if r is None or r.get('state') == 'FAILED_RETRYABLE' or (
                    r.get('expires_at') is not None and now >= r['expires_at']):
                if _write(b, k, current, fresh, ttl_at):
                    return ClaimResult(ClaimStatus.CLAIMED, owner=owner)
                continue
            if fp is not None and r.get('fp') is not None and fp != r['fp']:
                return ClaimResult(ClaimStatus.CONFLICT)
            state = r.get('state')
            if state == 'SUCCEEDED':
                return ClaimResult(ClaimStatus.REPLAY, result=json.loads(r.get('result') or 'null'))
            if state == 'FAILED_FINAL':
                return ClaimResult(ClaimStatus.FAILED_FINAL)
            expired = state == 'IN_PROGRESS' and now >= float(r.get('lease_until') or 0)
            if state == 'UNKNOWN' or expired:
                if not kw.get('recover'):
                    return ClaimResult(ClaimStatus.RECOVERY_REQUIRED)
                taken = dict(r, state='IN_PROGRESS', owner=owner, lease_until=now + lease)
                if _write(b, k, current, taken, r.get('expires_at')):
                    return ClaimResult(ClaimStatus.CLAIMED, owner=owner)
                continue
            return ClaimResult(ClaimStatus.IN_PROGRESS, owner=r.get('owner'))
        raise _exhausted(f'claim of {idempotency_key!r}')

    def _settle(self, idempotency_key, kw, state: str, result=None) -> bool:
        k, b = self._k(idempotency_key, kw), self.backend
        stored = b.dump(result) if result is not None else None
        for _ in range(_MAX_ATTEMPTS):
            current = b.get(k)
            r = current[0] if current else None
            if r is None or r.get('state') != 'IN_PROGRESS' or r.get('owner') != kw.get('owner'):
                return False                      # a stale owner: its lease was taken over
            new = dict(r, state=state)
            if stored is not None:
                new['result'] = stored
            if _write(b, k, current, new, r.get('expires_at')):
                return True
        raise _exhausted(f'settling {idempotency_key!r}')

    def complete(self, idempotency_key, result, config=None, **kw) -> bool:
        return self._settle(idempotency_key, kw, 'SUCCEEDED', result if result is not None else {})

    def fail(self, idempotency_key, retryable=True, config=None, **kw) -> bool:
        outcome = kw.get('outcome')
        unknown = outcome == PhysicalOutcome.UNKNOWN or outcome == 'UNKNOWN'
        return self._settle(idempotency_key, kw,
                            'UNKNOWN' if unknown else ('FAILED_RETRYABLE' if retryable else 'FAILED_FINAL'))

    def state_of(self, key, tenant_id=None) -> Optional[str]:
        current = self.backend.get(self._k(key, {'tenant_id': tenant_id}))
        if current:
            return current[0].get('state')
        return 'UNKNOWN' if self._in_doubt(key, {'tenant_id': tenant_id}, self.clock()) else None


# ----------------------------------------------------------- transactional
class CasTransactionalStore(BaseTransactionalStore):
    """Versioned JSON rows; put_if_version() is a replace-if-unchanged after checking the
    version and the fence that were read.

    v1.7.3: put_if_version(..., outbox=[records]) commits the records with the row through
    ``backend.commit`` (a Firestore batch, a Cosmos DB transactional batch). The store must be
    built with ``outbox=``, an outbox store in the SAME database.

    v1.16.0 (E2A-061): a table whose name contains '#' has a key form of its own. If a row of it exists
    only in the old form, every operation raises RecoveryRequired and changes nothing."""
    capabilities = frozenset({'transactional_store'})

    def __init__(self, backend: CasBackend, clock: Callable[[], float] = time.time, outbox=None):
        self.backend, self.clock, self.outbox = backend, clock, outbox

    @staticmethod
    def _k(key: str, kw: Dict) -> str:
        return '#'.join(scoped_key('ROW', kw.get('table_or_collection_name') or 'default', key)[:2])

    def _row(self, key: str, kw: Dict):
        """The stored row; raises when only a row in the old form exists that may be this table's."""
        current = self.backend.get(self._k(key, kw))
        if current is None:
            name = kw.get('table_or_collection_name') or 'default'
            rest = scoped_key('ROW', name, key)[2]
            old = self.backend.get(f'ROW#{rest}') if rest else None
            if old and may_be_ours(old[0]):
                raise row_in_doubt(name, key)
        return current

    @staticmethod
    def _mark(key: str, kw: Dict) -> Dict[str, str]:
        return scope_mark(kw.get('table_or_collection_name') or 'default', key)

    def get(self, key, config=None, **kw):
        found = self.get_versioned(key, config, **kw)
        return found[0] if found else None

    def get_versioned(self, key, config=None, **kw):
        current = self._row(key, kw)
        if not current:
            return None
        return json.loads(current[0]['value']), int(current[0]['version'])

    def put(self, key, value, config=None, **kw) -> bool:
        k, b, text = self._k(key, kw), self.backend, self.backend.dump(value)
        for _ in range(_MAX_ATTEMPTS):
            current = self._row(key, kw)
            doc = dict(current[0]) if current else {}
            doc.update(value=text, version=int(doc.get('version') or 0) + 1, **self._mark(key, kw))
            if _write(b, k, current, doc):
                return True
        raise _exhausted(f'put of {key!r}')

    def delete(self, key, config=None, **kw) -> bool:
        return self._row(key, kw) is not None and self.backend.delete(self._k(key, kw))

    def put_if_version(self, key, value, expected_version, config=None, **kw) -> CommitResult:
        k, b, text = self._k(key, kw), self.backend, self.backend.dump(value)
        token, records = kw.get('fencing_token'), list(kw.get('outbox') or ())
        if records and self.outbox is None:
            raise ValueError('outbox records given, but this store has no outbox (construct it with outbox=)')
        for _ in range(_MAX_ATTEMPTS):
            current = self._row(key, kw)
            r = current[0] if current else None
            version = int(r['version']) if r else None
            fence = r.get('fence') if r else None
            if token is not None and fence is not None and int(token) < int(fence):
                return CommitResult('FENCED', current_version=version)
            if version != expected_version:
                return CommitResult('CONFLICT', current_version=version)
            doc = {'value': text, 'version': (expected_version or 0) + 1, **self._mark(key, kw)}
            if token is not None or fence is not None:
                doc['fence'] = int(token) if token is not None else int(fence)
            if _write(b, k, current, doc, outbox=self.outbox, records=records):
                return CommitResult('COMMITTED', version=doc['version'])
        raise _exhausted(f'commit of {key!r}')


# ------------------------------------------------------------------- lease
class CasLease(BaseDistributedLock):
    """One document per lock key. Release clears the owner and keeps the document, so the
    fencing token is strictly increasing for the key's whole life."""
    capabilities = frozenset({'lease'})

    def __init__(self, backend: CasBackend, clock: Callable[[], float] = time.time):
        self.backend, self.clock = backend, clock

    @staticmethod
    def _k(key: str) -> str:
        return f'LEASE#{key}'

    def acquire(self, lock_key, ttl_seconds, config=None, **kw) -> Optional[LeaseHandle]:
        k, b = self._k(lock_key), self.backend
        for _ in range(_MAX_ATTEMPTS):
            now = self.clock()
            current = b.get(k)
            r = current[0] if current else {}
            if r.get('owner') and float(r.get('expires_at') or 0) > now:
                return None
            owner, expires = str(uuid.uuid4()), now + float(ttl_seconds)
            fence = int(r.get('fence') or 0) + 1
            if _write(b, k, current, {'owner': owner, 'expires_at': expires, 'fence': fence}):
                return LeaseHandle(lock_key, owner, fence, expires)
        raise _exhausted(f'acquire of {lock_key!r}')

    def renew(self, handle, ttl_seconds=None, config=None, **kw) -> bool:
        k, b = self._k(handle.key), self.backend
        for _ in range(_MAX_ATTEMPTS):
            now = self.clock()
            current = b.get(k)
            r = current[0] if current else {}
            if r.get('owner') != handle.owner_token or float(r.get('expires_at') or 0) <= now:
                return False
            expires = now + float(ttl_seconds or 60)
            if _write(b, k, current, dict(r, expires_at=expires)):
                handle.expires_at = expires
                return True
        raise _exhausted(f'renew of {handle.key!r}')

    def release(self, handle, config=None, **kw) -> None:
        k, b = self._k(handle.key), self.backend
        for _ in range(_MAX_ATTEMPTS):
            current = b.get(k)
            if not current or current[0].get('owner') != handle.owner_token:
                return
            if _write(b, k, current, {'fence': int(current[0]['fence'])}):
                return


# -------------------------------------------------------------- checkpoint
class CasCheckpointStore(BaseCheckpointStore):
    """A paused workflow's checkpoint as JSON, with its status beside it, so that decide() is
    one replace-if-unchanged (PENDING -> APPROVED | REJECTED)."""
    capabilities = frozenset({'checkpoint_store'})
    save_if_absent = True

    def __init__(self, backend: CasBackend, clock: Callable[[], float] = time.time,
                 ttl_seconds: Optional[int] = None):
        self.backend, self.clock, self.ttl_seconds = backend, clock, ttl_seconds

    @staticmethod
    def _k(checkpoint_id: str) -> str:
        return f'CKPT#{checkpoint_id}'

    def _ttl_at(self):
        return (self.clock() + self.ttl_seconds) if self.ttl_seconds else None

    def save(self, checkpoint, config=None, **kw) -> bool:
        """Create if absent; False when the id exists (v1.15.0, E2A-013)."""
        k, b = self._k(checkpoint['checkpoint_id']), self.backend
        doc = {'data': b.dump(checkpoint), 'status': checkpoint.get('status', 'PENDING'),
               'tenant_id': checkpoint.get('tenant_id') or '-'}
        return _write(b, k, None, doc, self._ttl_at())

    def load(self, checkpoint_id, config=None, **kw):
        current = self.backend.get(self._k(checkpoint_id))
        if not current:
            return None
        r = current[0]
        cp = json.loads(r['data'])
        if kw.get('tenant_id') and cp.get('tenant_id') != kw['tenant_id']:
            return None
        cp['status'] = r['status']
        if 'decided_by' in r:
            cp['decided_by'], cp['decided_at'] = r['decided_by'], r.get('decided_at')
        if r.get('decision_reason'):
            cp['decision_reason'] = r['decision_reason']
        return cp

    def decide(self, checkpoint_id, status, decided_by, config=None, **kw) -> bool:
        k, b = self._k(checkpoint_id), self.backend
        for _ in range(_MAX_ATTEMPTS):
            current = b.get(k)
            if not current or current[0].get('status') != 'PENDING':
                return False
            new = dict(current[0], status=status, decided_by=decided_by, decided_at=self.clock())
            if kw.get('decision_reason'):                     # v1.17.0
                new['decision_reason'] = kw['decision_reason']
            if _write(b, k, current, new, self._ttl_at()):
                return True
        raise _exhausted(f'decision on checkpoint {checkpoint_id!r}')
