"""Internal: calling hooks under the declared-parameter contract (v1.2).

A hook declares a parameter named `ctx`. It receives exactly the parameters it declares,
from those its step makes available; declaring one the step does not offer (for example
io_modify before the act step) is an error. Since v1.3 a hook without `ctx` (the v1.1
keyword signature) is refused when its class is defined.
"""
import functools
import inspect
import warnings
from typing import Any, Callable, Dict

# v1.29.0: hook parameters that have a clearer name. The old name works for one release and warns
RENAMED = {'messages': 'agent_log'}     # the agent's output log; `messages` also means the prompt sent to a model


def optional_port(fn: Callable) -> Callable:
    """Mark a public port method that an adapter may implement (v1.25.0). It has a safe default, so it
    is not abstract, and overriding it is no R1 finding of e2a.conformance."""
    fn.__e2a_optional_port__ = True
    return fn


def declares_ctx(fn: Callable) -> bool:
    """Does this hook have a parameter named `ctx`, that is, the v1.2 signature?"""
    try:
        return 'ctx' in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False


def call_hook(fn: Callable, step: str, available: Dict[str, Any]) -> Any:
    """Call a v1.2 hook with the declared parameters, taken by name from `available`."""
    params = inspect.signature(fn).parameters
    args = {}
    for name, p in params.items():
        if p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD):
            continue
        if name in available:
            args[name] = available[name]
        elif RENAMED.get(name) in available:
            args[name] = available[RENAMED[name]]
            _warn_renamed(fn, name)
        elif p.default is p.empty:
            offered = ', '.join(sorted(available))
            raise TypeError(f"{getattr(fn, '__qualname__', fn)}: '{name}' is not available in {step} "
                            f"(this step offers: {offered})")
    return fn(**args)


def _warn_renamed(fn: Callable, name: str) -> None:
    """Point at the hook itself: the caller is the framework."""
    code = getattr(inspect.unwrap(getattr(fn, '__func__', fn)), '__code__', None)
    text = (f"{getattr(fn, '__qualname__', fn)}: the hook parameter '{name}' is now '{RENAMED[name]}'; the old name "
            'stops working in the next minor release')
    if code is None:
        warnings.warn(text, DeprecationWarning, stacklevel=3)
    else:
        warnings.warn_explicit(text, DeprecationWarning, code.co_filename, code.co_firstlineno,
                               module=fn.__module__)


def accepts_old_names(fn: Callable) -> Callable:
    """For a base hook a subclass may call through super(): a keyword under its old name still arrives. The
    signature, by which E2A finds what to pass, shows the new name."""
    @functools.wraps(fn)
    def call(*args: Any, **kwargs: Any) -> Any:
        for old, new in RENAMED.items():
            if old in kwargs:
                _warn_renamed(fn, old)
                kwargs[new] = kwargs.pop(old)
        return fn(*args, **kwargs)
    return call


def refuse_v11_hooks(cls: type, hooks) -> None:
    """v1.3: a hook a class defines must declare the v1.2 parameters ('state, ctx, ...').
    The v1.1 keyword signature (config=None, **kwargs) was deprecated in v1.2 and is refused
    here, when the class is defined, naming the hook."""
    for name in hooks:
        fn = cls.__dict__.get(name)
        if callable(fn) and not declares_ctx(fn):
            raise TypeError(f"{cls.__qualname__}.{name} uses the v1.1 keyword signature, removed in E2A v1.3: "
                            f"declare the v1.2 contract parameters ('state, ctx, ...'); see the Implementation "
                            f"Playbook 2.20")
