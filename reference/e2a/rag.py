"""E2A: BaseRAGPipeline (read side) and BaseIndexingPipeline (write side).

Split from e2a_base.py in v1.2.0 without code changes; e2a_base re-exports every name."""
import os
import re
import json
import uuid
import time
import asyncio
import inspect
import hashlib
import logging
import threading
import contextlib
import random
import concurrent.futures
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, AsyncGenerator, Callable, Dict, FrozenSet, List, Mapping, Optional, Sequence, Union

from .config import E2A_CONFIG, resolve_config
from ._contract import optional_port
from ._propagation import _PropagationMixin
# ==================================================
# BaseRAGPipeline
# ==================================================
 
class BaseEmbeddingModel(ABC):
    """Port (v1.2): one embedding model shared by the indexing and the retrieval side,
    so documents and queries are embedded by the same model by construction.
    v1.6.1: `dimensions` (None = not declared) is checked against the index's."""
    model_id: str = 'unspecified'
    dimensions: Optional[int] = None

    @abstractmethod
    def embed_documents(self, texts: List[str]) -> List[List[float]]:
        """One vector per text."""

    @abstractmethod
    def embed_query(self, text: str) -> List[float]:
        """The vector of one query."""


class FilterNotSupported(ValueError):
    """A filter was given to a retrieval that cannot make it a part of its search. Nothing was searched."""


_FIELD_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_]{0,63}')
FilterValue = Union[str, int, float, bool]


class SearchFilter:
    """Which passages a search may return (v1.25.0, E2A-065): every named field must have one of its
    allowed values.

        SearchFilter(equals={'department': 'hr'}, one_of={'region': ['eu', 'uk']})

    `conditions` is what an index translates into its own query: a tuple of (field, allowed values),
    all of which must hold. The namespace of the tenant always applies as well; a filter only narrows.
    A field name is a plain identifier. A value is a str, int, float or bool; a str may hold any character,
    so an index that builds a query text must quote it. A passage stored without the field is not found. An empty filter, an empty
    list of values and None are refused: they are more often a missing right than "show everything"."""

    def __init__(self, equals: Optional[Mapping[str, FilterValue]] = None,
                 one_of: Optional[Mapping[str, Sequence[FilterValue]]] = None) -> None:
        given = [(field, (value,)) for field, value in dict(equals or {}).items()]
        for field, values in dict(one_of or {}).items():
            if not isinstance(values, (list, tuple, set, frozenset)):
                raise ValueError(f'filter: the allowed values of {field!r} must be a list')
            given.append((field, tuple(values)))
        for field, values in given:
            if not isinstance(field, str) or not _FIELD_NAME.fullmatch(field):
                raise ValueError(f'filter: {field!r} is not a field name (letters, digits and _)')
            if not values:
                raise ValueError(f'filter: no value is allowed for {field!r}, so nothing could be found')
            if any(not isinstance(v, (str, int, float)) or v != v for v in values):
                raise ValueError(f'filter: a value of {field!r} is not a str, int, float or bool')
        if not given:
            raise ValueError('filter: it names no field; pass None to search without a filter')
        self.conditions = tuple(given)

    def __eq__(self, other: Any) -> bool:
        return isinstance(other, SearchFilter) and self.conditions == other.conditions

    def __hash__(self) -> int:
        return hash(self.conditions)

    def __repr__(self) -> str:
        return f'SearchFilter({", ".join(f"{field} in {list(values)}" for field, values in self.conditions)})'

    @classmethod
    def of(cls, value: Union['SearchFilter', Mapping[str, Any], None]) -> Optional['SearchFilter']:
        """A SearchFilter from the short form {'department': 'hr', 'region': ['eu', 'uk']}: a list, tuple
        or set names the allowed values, anything else one value. None stays None (no filter)."""
        if value is None or isinstance(value, SearchFilter):
            return value
        if not isinstance(value, Mapping):
            raise ValueError(f'filter: a SearchFilter or a mapping is needed, not {type(value).__name__}')
        many = {k: v for k, v in value.items() if isinstance(v, (list, tuple, set, frozenset))}
        return cls(equals={k: v for k, v in value.items() if k not in many}, one_of=many)

    def matches(self, passage: Mapping[str, Any]) -> bool:
        """Does this chunk or hit satisfy every condition? For an index that selects its candidates in
        Python. A field is read from the passage's `metadata`, else from the passage itself; a missing
        field, a list, and another type ('1' for 1, True for 1) do not match."""
        return all(any(_same_value(chunk_field(passage, field), v) for v in values)
                   for field, values in self.conditions)


def _same_value(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    numbers = (int, float)
    return (isinstance(a, str) and isinstance(b, str) or isinstance(a, numbers) and isinstance(b, numbers)) and a == b


def chunk_field(passage: Mapping[str, Any], field: str) -> Any:
    """A named field of a chunk or a hit (v1.25.0): from its `metadata`, else from the top level; None
    when it has neither."""
    metadata = passage.get('metadata')
    if isinstance(metadata, Mapping) and field in metadata:
        return metadata[field]
    return passage.get(field)


HIT_FIELDS = ('source', 'page', 'version')


def standard_hit(hit: Mapping[str, Any]) -> Dict[str, Any]:
    """The hit with the fields a citation needs at its top level (v1.25.0): `source` (where the
    document is: a URI or a title), `page` (or section) and `version` (of the document, as people
    name it). An index calls it on its hits. A field that the chunk was stored without stays absent."""
    found = {name: chunk_field(hit, name) for name in HIT_FIELDS if hit.get(name) is None}
    return {**hit, **{name: value for name, value in found.items() if value is not None}}


class BaseVectorIndex(ABC):
    """Port (v1.2): the index both sides share, namespaced per tenant.
    v1.6.1: `dimensions` (None = not declared) must equal the embedding model's.
    v1.23.0: `keyword_search` True: search() also works without a vector (query_vector None).

    v1.25.0: three abilities that an index declares only when it has them. Without them it works as before.

    supports_filter          search() takes `filter` and makes it a part of the search (E2A-065)
    supports_change_numbers  apply_change() keeps the number of the last change of each document, and a
                             marker after a deletion, so a late event does not win (E2A-064)
    description_scope        read_description() and write_description() keep which embedding model filled
                             the index: 'index' for one entry, 'namespace' for one per tenant

    A hit is a dict with `text`, `score`, the ids of chunk and document, and, when the chunk was stored
    with them, `source`, `page` and `version` (see standard_hit())."""
    dimensions: Optional[int] = None
    keyword_search: bool = False
    supports_filter: bool = False
    supports_change_numbers: bool = False
    description_scope: Optional[str] = None

    @abstractmethod
    def upsert(self, namespace: str, chunks: List[Dict[str, Any]], vectors: List[List[float]]) -> None:
        """Write chunks idempotently by chunk id."""

    @abstractmethod
    def delete(self, namespace: str, doc_id: str) -> None:
        """Remove every chunk of doc_id."""

    @abstractmethod
    def search(self, namespace: str, query_text: str, query_vector: Optional[List[float]], top_k: int,
               filter: Optional[SearchFilter] = None) -> List[dict]:
        """Hybrid keyword + vector search. query_vector is None only with keyword_search.
        `filter` is passed only to an index with supports_filter. It must select the candidates inside
        the search, together with the namespace: the result is the best top_k of the passages that match.
        Never search first and drop hits afterwards: that loses matches beyond top_k."""

    @optional_port
    def apply_change(self, namespace: str, doc_id: str, change_number: int, chunks: Optional[List[Dict[str, Any]]],
                     vectors: Optional[List[List[float]]]) -> bool:
        """Bring one document to the state after change `change_number` (v1.25.0): replace all its chunks
        by these, or, when chunks is None, delete it and keep a marker with the number. Only for
        supports_change_numbers. Returns False, and changes nothing, when the event is stale:

          upsert   the last number is higher, or equal and that change was a deletion
          delete   the last number is higher

        An equal number is the same change delivered again: it is applied again and returns True.
        Comparing and writing must be one atomic step for each document (a transaction, or a write on
        condition of the stored number); an index that cannot do this must not declare the ability."""
        raise NotImplementedError(f'{type(self).__name__} keeps no change numbers (supports_change_numbers)')

    @optional_port
    def read_description(self, namespace: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """The stored {'embedding_model': str, 'dimensions': int or None}, or None without an entry
        (v1.25.0). `namespace` matters only with description_scope 'namespace'."""
        return None

    @optional_port
    def write_description(self, description: Dict[str, Any], namespace: Optional[str] = None) -> None:
        """Store the description (v1.25.0). If there is one already, keep it: the first writer wins."""
        raise NotImplementedError(f'{type(self).__name__} stores no description (description_scope)')

    @optional_port
    def is_empty(self, namespace: Optional[str] = None) -> bool:
        """Does the index (or the namespace) hold no vectors yet? Only then does the framework write a
        description (v1.25.0). Default False, the safe answer: an index filled earlier gets a warning."""
        return False


class BaseReranker(ABC):
    """Port (v1.6.1, design note MP-04, P17): reorders retrieved hits for a query (a
    cross-encoder, a managed rerank service). Bound as BaseRAGPipeline.reranker, it is the
    default _rerank; a pipeline that implements _rerank itself keeps doing so."""
    model_id: str = 'unspecified'

    @abstractmethod
    def rerank(self, query: str, hits: List[dict], top_n: int, config: Dict[str, Any] = None) -> List[dict]:
        """The top_n hits, best first, each with a `rerank_score`. Must not add hits."""


def check_dimensions(embedding_model: Optional['BaseEmbeddingModel'], vector_index: Optional['BaseVectorIndex']) -> None:
    """v1.6.1: an index built for one vector size cannot serve another model's vectors.
    Raises ValueError when both declare `dimensions` and they differ."""
    a = getattr(embedding_model, 'dimensions', None)
    b = getattr(vector_index, 'dimensions', None)
    if a is not None and b is not None and int(a) != int(b):
        raise ValueError(f'embedding model {getattr(embedding_model, "model_id", "?")!r} makes {a}-dimension '
                         f'vectors; the vector index expects {b}')


def check_description(embedding_model: Optional['BaseEmbeddingModel'], vector_index: Optional['BaseVectorIndex'],
                      namespace: Optional[str] = None, write: bool = False) -> bool:
    """v1.25.0 (EMP-039): vectors of one model say nothing to the queries of another, even with equal
    dimensions. Compares the model with the description stored in the index:

      differs   ValueError
      missing   an empty index gets the description when `write`; for a filled one a warning is logged,
                because nobody knows which model filled it

    Does nothing for an index without description_scope, and for a model without a model_id. Returns
    False when it has to be asked again: the index was still empty, and `write` was not set."""
    model_id = getattr(embedding_model, 'model_id', None)
    if not getattr(vector_index, 'description_scope', None) or model_id in (None, 'unspecified'):
        return True
    wanted = {'embedding_model': str(model_id), 'dimensions': getattr(embedding_model, 'dimensions', None)}
    where = f'{type(vector_index).__name__}' + (f' ({namespace})' if vector_index.description_scope == 'namespace' else '')
    stored = vector_index.read_description(namespace)
    if stored is None:
        if not vector_index.is_empty(namespace):
            logging.warning('%s holds vectors but not which embedding model made them. If it was not %r, the search '
                            'is wrong: fill a new index. If it was, store it with write_description().', where, model_id)
            return True
        if not write:
            return False
        vector_index.write_description(wanted, namespace)
        stored = vector_index.read_description(namespace) or wanted         # another writer may have been first
    differs = [f'{key} {stored[key]!r}, not {value!r}' for key, value in wanted.items()
               if value is not None and stored.get(key) is not None and stored[key] != value]
    if differs:
        raise ValueError(f'{where} was filled with {" and ".join(differs)}: use that model, or fill a new index')
    return True


def _check_description_once(pipeline: Any, namespace: str, write: bool) -> None:
    """Before the first use of an index (or of a namespace) by a pipeline."""
    index = pipeline.vector_index
    scope = getattr(index, 'description_scope', None)
    if scope is None:
        return
    key = (id(index), id(pipeline.embedding_model), namespace if scope == 'namespace' else None)
    done = pipeline.__dict__.setdefault('_e2a_described', set())
    if key not in done and check_description(pipeline.embedding_model, index, key[2], write):
        done.add(key)


class BaseRAGPipeline(ABC, _PropagationMixin):
    """Read side. Public: retrieve() and (v1.2) evaluate_answer(). Optional v1.2 ports:
    `embedding_model` (BaseEmbeddingModel) and `vector_index` (BaseVectorIndex); with
    them, _embed_query and _search_index have working defaults."""

    embedding_model: Optional[BaseEmbeddingModel] = None
    vector_index: Optional[BaseVectorIndex] = None
    reranker: Optional[BaseReranker] = None          # v1.6.1
    namespace_prefix: str = 'rag'
    # v1.25.0 (E2A-065): True on a pipeline whose own _search_index makes kwargs['filter'] a part of its search
    supports_filter: bool = False
    # v1.25.0: names a hook of this class reads from **kwargs without declaring them as parameters
    retrieve_options: FrozenSet[str] = frozenset()

    def retrieve(self, query: str, config: Dict[str, Any] = None,
                 tenant_id: str = None, ctx: Any = None,
                 filter: Union[SearchFilter, Mapping[str, Any], None] = None, **kwargs) -> List[dict]:
        """Public: the passages of this tenant that fit the query, best first.

        `filter` (v1.25.0, E2A-065) limits the search to passages with these field values, for rights
        inside one tenant: a SearchFilter, or {'department': 'hr', 'region': ['eu', 'uk']}. It is part of
        the search. FilterNotSupported when the index, or this pipeline's own _search_index, does not
        declare supports_filter. The caller derives it from the verified identity, never from the request text.

        kwargs: top_k, rerank_top_n, any registered config key, and what the hooks of this class declare
        (parameters, or retrieve_options). Any other name raises TypeError: it was ignored before v1.25.0.

        With a bound reranker the search returns `rag_candidates` passages (default 20, at least top_k)
        for it to choose from; the answer is still cut to rerank_top_n, else top_k."""
        config = config or {}
        self.__refuse_unknown(kwargs)
        wanted = SearchFilter.of(filter)
        if wanted is not None:
            self.__require_filter_support()
        if ctx is not None:                      # v1.2: the tenant comes from the request context
            if tenant_id and tenant_id != ctx.tenant_id:
                raise ValueError('retrieve(): tenant_id differs from ctx.tenant_id')
            tenant_id = ctx.tenant_id
        if not tenant_id:                        # v1.22.0 (E2A-011): never search every tenant's passages
            raise ValueError('retrieve(): a tenant_id is required (pass ctx, or tenant_id)')
        if self.vector_index is not None:
            _check_description_once(self, f'{self.namespace_prefix}_{tenant_id}', write=False)
        vector = self._embed_query(query, config, **kwargs)
        search = dict(kwargs, **({'filter': wanted} if wanted is not None else {}))
        if self.reranker is not None:            # v1.25.0 (EMP-043): more to choose from than the answer needs
            top_k = int(kwargs.get('top_k', resolve_config('rag_top_k', config, kwargs)))
            search['top_k'] = max(top_k, int(resolve_config('rag_candidates', config, kwargs)))
        # hybrid: the index gets BOTH the raw text (keyword/BM25 leg)
        # and the vector (semantic leg) and fuses them itself.
        results = self._search_index(query_text=query, query_vector=vector,
                                     config=config, tenant_id=tenant_id, **search)
        # v1.5.1: the reranker gets the query (kwargs['query']), so it can score pairs
        reranked = self._rerank(results, config, query=query, **kwargs)
        if self.reranker is not None:
            return list(reranked)[:int(kwargs.get('rerank_top_n') or resolve_config('rerank_top_n', config, kwargs) or top_k)]
        return reranked

    def __refuse_unknown(self, kwargs: Dict[str, Any]) -> None:
        known = set(E2A_CONFIG) | _RETRIEVE_OPTIONS | set(self.retrieve_options)
        unknown = sorted(set(kwargs) - known)
        if unknown:                              # only then: what do the hooks of this class declare?
            hooks = [vars(cls)[name] for cls in type(self).__mro__ for name in ('_embed_query', '_search_index', '_rerank')
                     if inspect.isfunction(vars(cls).get(name))]
            declared = {p.name for hook in hooks for p in inspect.signature(hook).parameters.values()
                        if p.kind is not p.VAR_KEYWORD} - _RETRIEVE_FIXED
            unknown = [name for name in unknown if name not in declared]
        if unknown:
            raise TypeError(f'{type(self).__name__}.retrieve() got unknown argument(s) {", ".join(unknown)}. To limit the '
                            f'search, pass filter={{...}}. A name that a hook of the class reads must be a parameter of '
                            f'that hook or stand in retrieve_options')

    def __require_filter_support(self) -> None:
        own_search = getattr(self._search_index, '__func__', None) is not BaseRAGPipeline._search_index
        searcher, method = (self, '_search_index') if own_search else (self.vector_index, 'search')
        if searcher is not None and not _filters(searcher, method):
            raise self.__unfiltered(searcher, method)

    @staticmethod
    def __unfiltered(searcher: Any, method: str) -> FilterNotSupported:
        return FilterNotSupported(f'{type(searcher).__name__} does not declare that its {method}() filters '
                                  f'(supports_filter = True in the class that defines it), so the filter was '
                                  f'refused, not ignored')
 
    def evaluate_answer(self, answer: str, retrieved: Optional[List[dict]] = None,
                        config: Dict[str, Any] = None, **kwargs) -> float:
        """Public (v1.2): score how well an answer is grounded in what was retrieved.
        A capability of its own (agents, release gates and golden sets call it); it
        delegates to the protected _evaluate_answer()."""
        return float(self._evaluate_answer(answer, config or {}, retrieved=retrieved or [], **kwargs))

    def _search_index(self, query_text, query_vector, config=None, tenant_id=None, **kwargs):
        """Hybrid keyword + vector search. Namespace the search to
        f'{tenant_index_prefix}_{tenant_id}'. kwargs: top_k, hybrid_alpha, and `filter` (a
        SearchFilter, v1.25.0) when the caller gave one and this class or the index supports it.
        query_vector is None when the pipeline has no embedding model.
        Default (v1.2): the shared vector_index port."""
        if self.vector_index is None:
            raise NotImplementedError('implement _search_index, or set vector_index')
        if query_vector is None and not self.vector_index.keyword_search:
            raise ValueError(f'{type(self).__name__} has no embedding_model, so it cannot search '
                             f'{type(self.vector_index).__name__} by meaning: set embedding_model, implement _embed_query, or declare '
                             'keyword_search = True on an index that can search by keyword alone')
        if kwargs.get('filter') is not None and not _filters(self.vector_index, 'search'):
            raise self.__unfiltered(self.vector_index, 'search')     # a pipeline that declared it, and passed it on
        return self.vector_index.search(f'{self.namespace_prefix}_{tenant_id}', query_text, query_vector,
                                        int(kwargs.get('top_k', resolve_config('rag_top_k', config, kwargs))),
                                        **({'filter': kwargs['filter']} if kwargs.get('filter') is not None else {}))

    def _rerank(self, results, config=None, **kwargs):
        """kwargs: rerank_top_n, query. Default (v1.6.1, was abstract): the bound `reranker`
        port, else the results in index order; both cut to rerank_top_n when it is set."""
        top_n = kwargs.get('rerank_top_n') or resolve_config('rerank_top_n', config, kwargs)
        results = list(results or [])
        if self.reranker is not None:
            ranked = self.reranker.rerank(kwargs.get('query') or '', results, int(top_n or len(results)), config)
            if len(ranked) > len(results):
                raise ValueError(f'{type(self.reranker).__name__}.rerank() returned hits it was not given')
            return ranked
        return results[:int(top_n)] if top_n else results
 
    @abstractmethod
    def _evaluate_answer(self, answer, config=None, **kwargs):
        """kwargs: groundedness_threshold"""
 
    def _embed_query(self, query, config=None, **kwargs):
        """Protected hook (v1.1.2): embed the query with the same model the indexing
        pipeline used for the documents. Default: the embedding_model port, else None (no
        vector: v1.23.0, E2A-022; it was the placeholder [0.0], which matches nothing)."""
        if self.embedding_model is not None:
            return self.embedding_model.embed_query(query)
        return None
 
def _filters(searcher: Any, method: str) -> bool:
    """Is supports_filter declared for the method that will run? A class that replaces the method of a
    parent has to declare it again: the promise of the parent says nothing about the new code."""
    if not getattr(searcher, 'supports_filter', False):
        return False
    for scope in (vars(searcher), *map(vars, type(searcher).__mro__)):
        if 'supports_filter' in scope:
            return True
        if method in scope:
            return False
    return False


# what retrieve() takes beside the registered config keys, and what it passes itself
_RETRIEVE_OPTIONS = frozenset({'top_k', 'deadline', 'correlation_id', 'io_config', 'idempotency_key', 'message_log',
                               'failed_keys'})
_RETRIEVE_FIXED = frozenset({'self', 'query', 'query_text', 'query_vector', 'results', 'config', 'tenant_id'})


# ==================================================
# BaseIndexingPipeline — write side of BaseRAGPipeline
# Fed by a change stream (CDC) or a bulk load; keeps the vector /
# keyword index consistent with the system of record.
# ==================================================
 
class BaseIndexingPipeline(ABC, _PropagationMixin):
    """Write side. Public: ingest(). Each document dict carries
    {'id', 'op': 'upsert'|'delete', 'text'/fields}. Per-document
    isolation: one failing document lands in failed_keys and never
    blocks the batch. The embedding model MUST match the one
    BaseRAGPipeline.retrieve() embeds queries with (same
    'embedding_model' key).

    v1.25.0 (E2A-064): a document may carry `change_number`, a whole number that the source system
    raises with every change of that document (a sequence, a log position, a row version). Never the clock
    of the consumer. An older event is then ignored and reported in `ignored_keys`, and a deletion
    stays deleted. The index must declare supports_change_numbers, else the document fails. Without a
    number nothing is compared, as before; do not mix both for one document."""

    embedding_model: Optional[BaseEmbeddingModel] = None      # v1.2 ports, as on BaseRAGPipeline
    vector_index: Optional[BaseVectorIndex] = None
    namespace_prefix: str = 'rag'
 
    def ingest(self, documents: List[Dict[str, Any]], config: Dict[str, Any] = None,
              correlation_id: str = None, io_config: Dict[str, Any] = None,
              idempotency_key: str = None, tenant_id: str = None,
              message_log: List[dict] = None, failed_keys: List[str] = None,
              ctx: Any = None, **kwargs) -> Dict[str, Any]:
        """Public entry point: write or delete each document in the index of the tenant. A document that fails goes
        to failed_keys and does not stop the others. Returns the counts `indexed` and `deleted`, with
        `failed_keys` and `ignored_keys`."""
        config = config or {}
        if ctx is not None:                      # v1.2: the tenant comes from the request context
            if tenant_id and tenant_id != ctx.tenant_id:
                raise ValueError('ingest(): tenant_id differs from ctx.tenant_id')
            tenant_id, correlation_id = ctx.tenant_id, correlation_id or ctx.correlation_id
        if not tenant_id:
            raise ValueError('tenant_id is required for indexing')
        correlation_id = correlation_id or str(uuid.uuid4())
        io_config = io_config or self._resolve_io_config(config, **kwargs)
        message_log = message_log if message_log is not None else []
        failed_keys = failed_keys if failed_keys is not None else []
        common = dict(correlation_id=correlation_id, io_config=io_config,
                      tenant_id=tenant_id, message_log=message_log)
        if self.vector_index is not None and self.embedding_model is not None:
            _check_description_once(self, f'{self.namespace_prefix}_{tenant_id}', write=False)
        indexed = deleted = 0
        ignored: List[Any] = []
        for doc in documents:
            doc_id = doc.get('id')
            try:
                if not self._commit_gate(doc_id, failed_keys, config, **kwargs):
                    continue
                number = _change_number(doc)
                if number is not None:
                    self.__require_change_numbers()
                if doc.get('op', 'upsert') == 'delete':
                    if number is not None and not self._apply_change(doc_id, number, None, None, config, **common, **kwargs):
                        ignored.append(doc_id)
                        continue
                    if number is None:
                        self._delete_from_index(doc_id, config, **common, **kwargs)
                    deleted += 1
                else:
                    chunks = self._chunk_documents(doc, config, **common, **kwargs)
                    vectors = self._embed_documents([c['text'] for c in chunks], config,
                                                **common, **kwargs)
                    if len(vectors) != len(chunks):
                        raise ValueError('embedding count != chunk count')
                    if vectors and self.vector_index is not None and self.embedding_model is not None:
                        # only now: a model that cannot embed must not become the model of an empty index
                        _check_description_once(self, f'{self.namespace_prefix}_{tenant_id}', write=True)
                    if number is not None and not self._apply_change(doc_id, number, chunks, vectors, config, **common, **kwargs):
                        ignored.append(doc_id)
                        continue
                    if number is None:
                        self._write_index(chunks, vectors, config, **common, **kwargs)
                    indexed += 1
            except Exception as e:
                failed_keys.append(doc_id)
                self._handle_error(e, doc, config, correlation_id=correlation_id,
                                   message_log=message_log, failed_keys=failed_keys, **kwargs)
        self._log(message_log, correlation_id, 'INFO', 'indexing_complete',
                  indexed=indexed, deleted=deleted, failed=len(failed_keys))
        if ignored:
            self._log(message_log, correlation_id, 'WARN', 'indexing_stale_events_ignored', doc_ids=list(ignored))
        return {'correlation_id': correlation_id, 'tenant_id': tenant_id, 'indexed': indexed, 'deleted': deleted,
                'failed_keys': failed_keys, 'ignored_keys': ignored}

    def __require_change_numbers(self) -> None:
        """A number that nobody compares would be the fault that it should prevent."""
        own = lambda name: getattr(getattr(self, name), '__func__', None) is not getattr(BaseIndexingPipeline, name)
        if own('_apply_change'):
            return
        if own('_write_index') or own('_delete_from_index'):
            raise ValueError(f'{type(self).__name__} writes to the index itself: to use change_number, implement _apply_change')
        if not getattr(self.vector_index, 'supports_change_numbers', False):
            raise ValueError(f'{type(self.vector_index).__name__} keeps no change numbers (supports_change_numbers), so a '
                             f'document with change_number is refused')
 
    @abstractmethod
    def _chunk_documents(self, document, config=None, **kwargs) -> List[Dict[str, Any]]:
        """Return [{'text': ..., 'metadata': {...}}]. kwargs: chunk_size, chunk_overlap"""
 
    def _embed_documents(self, texts, config=None, **kwargs) -> List[List[float]]:
        """kwargs: embedding_model — must equal the retrieval-side model."""
        if self.embedding_model is None:
            raise NotImplementedError('implement _embed_documents, or set embedding_model')
        return self.embedding_model.embed_documents(texts)
 
    def _write_index(self, chunks, vectors, config=None, tenant_id=None, **kwargs):
        """Write to f'{tenant_index_prefix}_{tenant_id}'. Must be idempotent
        on chunk id so CDC at-least-once delivery is safe."""
        if self.vector_index is None:
            raise NotImplementedError('implement _write_index, or set vector_index')
        self.vector_index.upsert(f'{self.namespace_prefix}_{tenant_id}', chunks, vectors)
 
    def _apply_change(self, doc_id, change_number, chunks, vectors, config=None, tenant_id=None, **kwargs) -> bool:
        """Hook (v1.25.0): write a document that has a change_number, or delete it (chunks None). False when
        the event is older than what the index has. Used instead of _write_index and _delete_from_index.
        Default: vector_index.apply_change(), which replaces the whole document in one atomic step."""
        return self.vector_index.apply_change(f'{self.namespace_prefix}_{tenant_id}', doc_id, change_number, chunks, vectors)

    def _delete_from_index(self, doc_id, config=None, tenant_id=None, **kwargs):
        """Remove every chunk of doc_id from the tenant namespace."""
        if self.vector_index is None:
            raise NotImplementedError('implement _delete_from_index, or set vector_index')
        self.vector_index.delete(f'{self.namespace_prefix}_{tenant_id}', doc_id)
 
    @abstractmethod
    def _handle_error(self, error, document, config=None, **kwargs):
        """Appends to failed_keys via kwargs['failed_keys'].append(...)"""


def _change_number(document: Mapping[str, Any]) -> Optional[int]:
    number = document.get('change_number')
    if number is not None and (type(number) is not int or number < 0):
        raise ValueError(f'change_number must be a whole number from the source system, not {number!r}')
    return number


class RAGPipeline:
    """Optional façade (v1.2): one object with three governed paths for a service that
    both indexes and retrieves. Each public method delegates to its own pipeline, which
    keeps its protected and private steps; the two sides stay separate classes, so they
    can still be deployed and scaled apart.

        rag = RAGPipeline(PolicyIndexing(...), PolicyRetrieval(...))
        rag.ingest(documents, tenant_id='acme')
        results = rag.retrieve('payment terms?', tenant_id='acme')
        score = rag.evaluate_answer(answer, results)

    Both sides must use the same embedding model: a mismatch is refused at construction. So is (v1.25.0)
    an index whose stored description names another model, see check_description()."""

    def __init__(self, indexing: BaseIndexingPipeline, retrieval: BaseRAGPipeline) -> None:
        a, b = indexing.embedding_model, retrieval.embedding_model
        check_dimensions(a, indexing.vector_index)              # v1.6.1
        check_dimensions(b, retrieval.vector_index)
        if a is not None and b is not None and a.model_id != b.model_id:
            raise ValueError(f'embedding models differ: indexing uses {a.model_id!r}, retrieval {b.model_id!r}')
        if (a is None) != (b is None):
            raise ValueError('set embedding_model on both sides or on neither')
        for side in (indexing, retrieval):
            if getattr(side.vector_index, 'description_scope', None) == 'index':       # a namespace: at its first use
                _check_description_once(side, '', write=False)
        self.indexing, self.retrieval = indexing, retrieval

    def ingest(self, documents: List[Dict[str, Any]], config: Dict[str, Any] = None, **kwargs) -> Dict[str, Any]:
        """BaseIndexingPipeline.ingest() of the indexing side."""
        return self.indexing.ingest(documents, config, **kwargs)

    def retrieve(self, query: str, config: Dict[str, Any] = None, **kwargs) -> List[dict]:
        """BaseRAGPipeline.retrieve() of the retrieval side."""
        return self.retrieval.retrieve(query, config, **kwargs)

    def evaluate_answer(self, answer: str, retrieved: Optional[List[dict]] = None,
                        config: Dict[str, Any] = None, **kwargs) -> float:
        """BaseRAGPipeline.evaluate_answer() of the retrieval side."""
        return self.retrieval.evaluate_answer(answer, retrieved, config, **kwargs)

