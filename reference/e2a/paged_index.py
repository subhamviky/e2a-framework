"""Append-only list of ids stored as fixed-size pages on a BaseTransactionalStore.

Keys are ``{name}:head`` and ``{name}:page:{n}`` with pages numbered from 0.
A missing head reads as ``{"pages": 1}`` and no version. A missing page reads
as ``{"ids": []}``. Appends use a versioned read and ``put_if_version``. A
rejected page compare-and-set is retried. A full page advances the head, and
the append is attempted again on the new page. The head write's result is not
inspected; the next loop reads whatever won.

An id already on the active page is left unchanged. An id from an earlier page
may be stored again after the head rolls over. Iteration yields each id once,
in first-seen order. Append does not deduplicate across pages, and a read is
not an atomic snapshot of every page.

``append`` reads again and retries after a lost compare-and-set, with a short random
pause, at most ``max_attempts`` times and not beyond an optional ``deadline``. Then it
raises ``ConcurrencyConflict`` (retryable), and the id is not on the list (v1.23.0, E2A-023).

Example::

    from e2a import PagedIndex
    from e2a_inmemory_adapters import InMemoryTransactionalStore

    index = PagedIndex(InMemoryTransactionalStore(), "approvals")
    index.append("APR-1")
    assert index.ids() == ["APR-1"]
"""
import random
import time
from typing import Iterator, List, Optional

from .core import ConcurrencyConflict, Deadline
from .ports import BaseTransactionalStore


class PagedIndex:
    """A list of ids that only grows, kept in pages of a transactional store, so that several replicas can append
    at the same time. Iterating gives each id once, in the order of the pages."""

    def __init__(self, rows: BaseTransactionalStore, name: str, page_size: int = 500,
                 max_attempts: int = 100) -> None:
        self.rows, self.name, self.page_size, self.max_attempts = rows, name, page_size, max_attempts

    def _head(self):
        return self.rows.get_versioned(f"{self.name}:head") or ({"pages": 1}, None)

    def append(self, item_id: str, deadline: Optional[Deadline] = None) -> None:
        """Add the id, unless its last page already has it. Tries again when another writer was first. Raises
        ConcurrencyConflict after max_attempts, or at the deadline."""
        for attempt in range(self.max_attempts):
            if deadline is not None and deadline.expired():
                raise ConcurrencyConflict(f"{item_id!r} was not appended to {self.name!r} before the deadline")
            head, head_version = self._head()
            page_key = f"{self.name}:page:{head['pages'] - 1}"
            page, page_version = self.rows.get_versioned(page_key) or ({"ids": []}, None)
            if item_id in page["ids"]:
                return
            if len(page["ids"]) < self.page_size:
                if self.rows.put_if_version(page_key, {"ids": page["ids"] + [item_id]}, page_version).committed:
                    return
            # The last page is full: open the next one (one replica wins; the others read again).
            elif self.rows.put_if_version(f"{self.name}:head", {"pages": head["pages"] + 1}, head_version).committed:
                continue
            pause = random.uniform(0, min(0.1, 0.001 * 2 ** min(attempt, 10)))    # another replica was first: read again
            time.sleep(min(pause, max(0.0, deadline.remaining())) if deadline is not None else pause)
        raise ConcurrencyConflict(f"{item_id!r} was not appended to {self.name!r}: {self.max_attempts} attempts lost "
                                  "to other writers")

    def __iter__(self) -> Iterator[str]:
        seen = set()
        for number in range(self._head()[0]["pages"]):
            for item_id in (self.rows.get(f"{self.name}:page:{number}") or {"ids": []})["ids"]:
                if item_id not in seen:
                    seen.add(item_id)
                    yield item_id

    def ids(self) -> List[str]:
        """All ids as a list."""
        return list(self)
