"""v1.25.0: streams, prices, spans, retrieval filters, document changes and critical evaluation cases."""
import asyncio
import contextvars
import json
import logging
import time

import pytest

from e2a import (BaseAgent, BaseLLMAgentService, BaseObservability, BaseToolService, ModelResult, Usage)

ASK = [{'role': 'user', 'content': 'What is due?'}]
QUIET = {'enable_semantic_cache': False, 'retry_base_backoff': 0.0, 'model_id': 'm1'}


class Service(BaseLLMAgentService):
    """answer: what a unary call returns. streams: one list per attempt; an exception in it is raised there."""

    def __init__(self, answer=None, streams=(), config=None):
        super().__init__({**QUIET, **(config or {})})
        self.answer, self.streams, self.attempts = answer, list(streams), 0

    async def _dispatch_upstream_call(self, messages, model_id, temperature, max_tokens, tools, stop_sequences,
                                      cache_handle, config, **kwargs):
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    async def _dispatch_upstream_stream(self, messages, model_id, temperature, max_tokens, config, **kwargs):
        pieces = self.streams[min(self.attempts, len(self.streams) - 1)]
        self.attempts += 1
        for piece in pieces:
            if isinstance(piece, Exception):
                raise piece
            if isinstance(piece, float):
                await asyncio.sleep(piece)
                continue
            yield piece


def infer(service, config=None, **kwargs):
    return asyncio.run(service.process_inference(ASK, config, tenant_id='t1', **kwargs))


# ------------------------------------------------------------------ usage and prices (EMP-025)
PRICES = {'input_per_mtok': 4.0, 'output_per_mtok': 20.0, 'cache_read_per_mtok': 0.4, 'cache_write_per_mtok': 5.0}


@pytest.mark.parametrize('prices, cost', [
    (PRICES, 1000 * 4 + 500 * 20 + 300 * 0.4 + 200 * 5),
    ({k: v for k, v in PRICES.items() if not k.startswith('cache')}, 1000 * 4 + 500 * 20 + 500 * 4),
    ({**PRICES, 'cache_read_per_mtok': 0}, 1000 * 4 + 500 * 20 + 200 * 5)])
def test_emp_025_each_kind_of_token_has_its_price(prices, cost):
    answer = ModelResult(text='ok', usage=Usage(1000, 500, cache_read_tokens=300, cache_write_tokens=200))
    out = infer(Service(answer), {'model_price_table': {'m1': prices}})
    assert out['cost_usd'] == pytest.approx(cost / 1e6) and out['tokens_used'] == 2000


def test_emp_025_a_usage_without_a_total_is_added_up():
    usage = {'input_tokens': 10, 'output_tokens': 5, 'cache_read_tokens': 3, 'cache_write_tokens': 2}
    assert infer(Service({'text': 'ok', 'usage': usage}))['tokens_used'] == 20


class Telemetry(BaseObservability):
    def __init__(self): self.emitted = []
    def _ship_logs(self, enriched_logs, config, **kwargs): pass
    def _emit_metrics(self, metrics, config, **kwargs): pass
    def _export_traces(self, correlation_id, logs, config, **kwargs): pass

    def _emit_histogram(self, name, value, dimensions=None, config=None, **kwargs):
        self.emitted.append((name, dimensions['direction'], value))


def test_emp_025_cached_tokens_reach_the_telemetry():
    engine = Telemetry()
    infer(Service(ModelResult(text='ok', usage=Usage(10, 5, 3, 2))), {'observability_engine': engine})
    assert engine.emitted == [('e2a.llm.tokens', d, v) for d, v in
                              (('input', 10.0), ('output', 5.0), ('cache_read', 3.0), ('cache_write', 2.0))]
