"""Per-turn ceilings, independent of transport retries, quotas and permits."""
from contextlib import contextmanager
from threading import Lock
from types import MappingProxyType

from .config import resolve_config
from .core import Deadline


class BudgetExceeded(PermissionError):
    """A reservation would pass a limit of the turn. Nothing was charged for it."""
    pass


class TurnBudget:
    """Reserve worst-case usage before each call, including final synthesis.

    Failed and cancelled attempts remain charged. No admission lock spans I/O.
    Cost is in millionths of the application's billing currency.

    A 'dispatch' reservation (v1.23.0, E2A-025) is for a call whose handler reserves its own
    model and tool calls: it checks deadline, depth, tokens and cost, but it is not counted as a
    call and takes no concurrency slot.
    """
    def __init__(self, config=None, *, overrides=None, deadline=None):
        limits = {key: resolve_config('adaptive_' + key, config, overrides)
                  for key in ('model_calls', 'tool_calls', 'tokens', 'cost_micros',
                              'seconds', 'concurrency', 'depth', 'delegation_calls')}
        if any(type(n) is not int or n <= 0 for n in limits.values()):
            raise ValueError('positive integer limits required')
        self.limits = MappingProxyType(limits)
        seconds = limits['seconds']
        self.deadline = Deadline.after(seconds) if deadline is None or deadline.remaining() > seconds else deadline
        self._used = dict(model_calls=0, tool_calls=0, tokens=0, cost_micros=0, delegation_calls=0)
        self._lock = Lock()
        self._active = 0

    @property
    def used(self):
        """What was reserved so far: model and tool calls, tokens, cost in millionths, and delegated calls if there
        were any."""
        with self._lock:
            return {key: value for key, value in self._used.items() if key != 'delegation_calls' or value}

    @contextmanager
    def reserve(self, kind, *, depth, tokens=0, cost_micros=None):
        """Charge one call before it runs, and yield the deadline of the turn for it. kind: model, tool, delegation
        or dispatch. tokens and cost_micros are upper bounds; a cost must be given, 0 for a free call. Raises
        BudgetExceeded when a limit is reached, and ValueError for a missing bound."""
        if kind not in ('model', 'tool', 'delegation', 'dispatch') or any(type(v) is not int or v < 0
                                                for v in (depth, tokens, cost_micros)):
            raise ValueError('explicit upper bounds required')
        if depth < 1 or (kind == 'model' and not tokens):
            raise ValueError('positive depth and model token reservation required')
        leaf = kind in ('model', 'tool')
        charges = {'tokens': tokens, 'cost_micros': cost_micros}
        if kind != 'dispatch':
            charges[kind + '_calls'] = 1
        with self._lock:
            self.deadline.check('adaptive call')
            if (depth > self.limits['depth'] or (leaf and self._active >= self.limits['concurrency'])
                    or any(self._used[k] + v > self.limits[k] for k, v in charges.items())):
                raise BudgetExceeded('turn limit reached')
            for key, value in charges.items():
                self._used[key] += value
            self._active += int(leaf)
        try:
            yield self.deadline
        finally:
            with self._lock:
                self._active -= int(leaf)
