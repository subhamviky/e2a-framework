"""Bindings and profiles: the composition root (v1.6.0, design note MP-02, proposal P1).

A profile names the class bound to each E2A seam and supplies configuration values:

    {"name": "anthropic_bedrock", "provider": "anthropic", "cloud": "aws",
     "features": ["tool_use", "guardrails"],
     "extends": "aws_base",                                   (optional: a profile to overlay)
     "bindings": {"llm_service": "e2a_providers.anthropic.bedrock:BedrockClaudeLLMService"},
     "config": {"model_id": "${LLM_MODEL_ID:-anthropic.claude-opus-5-5}", "llm_max_latency": 60}}

    from e2a.bindings import bindings_from_profile
    b = bindings_from_profile()                 # E2A_PROVIDER_PROFILE, or a name / path
    service = MyService(llm=b.llm_service)      # seams are built lazily, on first access
    workflow.execute(state, config=b.config(tools=tools))
    b.verify()                                  # at startup: required capabilities present

Rules
* **Only registered packages may be bound.** A profile is configuration, so it must not be
  able to import arbitrary code. Bindable: E2A's own modules, and packages registered as an
  entry point in the group ``e2a.providers`` (``e2a_providers = "e2a_providers"`` in the
  package's pyproject) or with register_provider_package(). A class passed in code
  (``factories=``) is not restricted: code is already trusted.
* **The profile is a configuration layer below the environment:** its values reach the
  config dict as ``profile_settings``, so resolve_config() reads
  ``kwargs > config > env > profile > default``. Explicit overrides are the config layer.
* **Formats:** JSON always; YAML when PyYAML is installed (``e2a-framework[profiles]``).
  ``${VAR}`` / ``${VAR:-default}`` placeholders are resolved at load; an unset one without a
  default is dropped, so the key falls through to E2A's own env and default.
* **Unknown seams and unknown profile fields are errors.**
"""
import importlib
import logging
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Union

from .capabilities import CapabilityError, capabilities_of, missing
from .config import E2A_CONFIG, resolve_config, unknown_config_keys

_log = logging.getLogger('e2a.bindings')

__all__ = ['SEAMS', 'Profile', 'Bindings', 'bindings_from_profile', 'register_provider_package',
           'available_profiles']

SEAMS = (
    'llm_service',            # BaseLLMAgentService            -> config['llm_service']
    'embedding_model',        # BaseEmbeddingModel
    'vector_index',           # BaseVectorIndex
    'reranker',               # a reranker for BaseRAGPipeline._rerank
    'rag_pipeline',           # BaseRAGPipeline
    'guardrail_stage',        # IngressStage for a governance engine
    'prompt_registry',        # BasePromptRegistry
    'mcp_gateway_tool',       # MCPToolService through a managed gateway
    'delegated_runtime',      # a managed agent runtime (a BaseLLMAgentService)
    'observability_engine',   # BaseObservability              -> config['observability_engine']
    'idempotency_store',      # BaseIdempotencyStore           -> config['idempotency_store']
    'checkpoint_store',       # BaseCheckpointStore            -> config['checkpoint_store']
    'credential_provider',    # BaseCredentialProvider         -> config['credential_provider']
    'message_broker',         # BaseMessageBroker (v1.7.0)     -> config['message_broker']
    'outbox_store',           # BaseOutboxStore (v1.7.0)       -> config['outbox_store']
    'identity_resolver',      # BaseIdentityResolver (v1.7.0)  -> config['identity_resolver']
    'transactional_store',    # BaseTransactionalStore (v1.7.0)-> config['transactional_store']
    'lease',                  # BaseDistributedLock (v1.7.0)   -> config['lease']
    'infra_provisioner',      # BaseInfraProvisioner (CI/CD time)
    'release_pipeline',       # BasePipeline (CI/CD time)
)
_CONFIG_SEAMS = ('llm_service', 'observability_engine', 'idempotency_store', 'checkpoint_store',
                 'credential_provider', 'message_broker', 'outbox_store', 'identity_resolver',
                 'transactional_store', 'lease')
_PROFILE_FIELDS = {'name', 'provider', 'cloud', 'description', 'features', 'recommends', 'bindings', 'config',
                   'extends'}
_BUILTIN_PACKAGES = {'e2a', 'e2a_simulated_llm', 'e2a_inmemory_adapters', 'e2a_adapters'}
_REGISTERED: set = set()
_PLACEHOLDER = re.compile(r'\$\{([A-Z0-9_]+)(?::-(.*?))?\}')
_DROP = object()
Factory = Union[str, Callable[..., Any]]


# ------------------------------------------------------------------ provider packages
def register_provider_package(name: str) -> None:
    """Allow a package's classes to be bound from profiles, and search its profiles."""
    importlib.import_module(name)
    _REGISTERED.add(name)


def _provider_packages() -> List[str]:
    names = set(_BUILTIN_PACKAGES) | _REGISTERED
    try:
        from importlib.metadata import entry_points
        names |= {ep.value.split(':')[0] for ep in entry_points(group='e2a.providers')}
    except Exception:                                    # pragma: no cover - metadata unavailable
        pass
    return sorted(names)


def _bindable(module: str) -> bool:
    return any(module == p or module.startswith(p + '.') for p in _provider_packages())


def _import(target: str) -> Callable[..., Any]:
    module, _, attr = target.partition(':')
    if not attr:
        raise ValueError(f"binding '{target}' must be 'package.module:ClassName'")
    if not _bindable(module):
        raise PermissionError(f"binding '{target}': '{module}' is not in a registered provider package "
                              f"(register it with the 'e2a.providers' entry point or register_provider_package)")
    return getattr(importlib.import_module(module), attr)


def _profile_dirs() -> List[Path]:
    dirs = [Path(__file__).parent / 'profiles']
    for name in _provider_packages():
        if name in _BUILTIN_PACKAGES and name != 'e2a_adapters':     # e2a-adapters ships the cloud profiles
            continue
        try:
            module = importlib.import_module(name)
        except ImportError:
            continue
        dirs.append(Path(module.__file__).parent)
    return dirs


# ------------------------------------------------------------------ profiles
def _interpolate(value: Any) -> Any:
    if isinstance(value, dict):
        out = {k: _interpolate(v) for k, v in value.items()}
        return {k: v for k, v in out.items() if v is not _DROP}
    if isinstance(value, list):
        return [v for v in (_interpolate(v) for v in value) if v is not _DROP]
    if not isinstance(value, str):
        return value
    whole = _PLACEHOLDER.fullmatch(value.strip())
    if whole:
        resolved = os.environ.get(whole.group(1), whole.group(2))
        return _DROP if resolved is None else resolved
    return _PLACEHOLDER.sub(lambda m: os.environ.get(m.group(1), m.group(2) or ''), value)


def _typed(config: Dict[str, Any]) -> Dict[str, Any]:
    """A placeholder yields a string; cast it with the key's registered type."""
    out = {}
    for key, value in config.items():
        spec = E2A_CONFIG.get(key)
        out[key] = spec.cast(value) if isinstance(value, str) and spec and spec.cast not in (str, None) else value
    return out


def _merge(base: Dict[str, Any], overlay: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(base)
    for key, value in overlay.items():
        out[key] = _merge(out[key], value) if isinstance(value, dict) and isinstance(out.get(key), dict) else value
    return out


def _read(path: Path) -> Dict[str, Any]:
    text = path.read_text(encoding='utf-8')
    if path.suffix == '.json':
        return json.loads(text)
    try:
        import yaml
    except ImportError as e:
        raise ImportError(f"{path.name}: YAML profiles need PyYAML: pip install 'e2a-framework[profiles]'") from e
    return yaml.safe_load(text)


def _find(name: str) -> Path:
    for directory in _profile_dirs():
        for suffix in ('.json', '.yaml', '.yml'):
            hits = sorted(directory.glob(f'**/profiles/{name}{suffix}')) + sorted(directory.glob(f'{name}{suffix}'))
            if hits:
                return hits[0]
    raise FileNotFoundError(f"no profile named '{name}' (available: {', '.join(available_profiles()) or 'none'})")


def available_profiles() -> List[str]:
    """The names of all profiles that E2A and the registered provider packages ship."""
    names = set()
    for directory in _profile_dirs():
        for suffix in ('json', 'yaml', 'yml'):
            names |= {p.stem for p in directory.glob(f'**/profiles/*.{suffix}')}
            names |= {p.stem for p in directory.glob(f'*.{suffix}') if directory.name == 'profiles'}
    return sorted(names)


@dataclass(frozen=True)
class Profile:
    """A named deployment: its provider and cloud, the features it needs, which class serves each seam (bindings),
    and its configuration values."""
    name: str
    provider: str
    cloud: str = ''
    description: str = ''
    features: List[str] = field(default_factory=list)
    recommends: List[str] = field(default_factory=list)     # v1.6.1: missing ones warn, not fail
    bindings: Dict[str, str] = field(default_factory=dict)
    config: Dict[str, Any] = field(default_factory=dict)
    source: Optional[str] = None
    # v1.7.0 (N2): secret keys the profile file sets to a literal value instead of ${VAR}
    literal_secrets: List[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: Dict[str, Any], source: Optional[str] = None, _seen: tuple = ()) -> 'Profile':
        """A profile from the data of a profile file. Applies `extends`, fills ${VAR} placeholders from the
        environment, and raises ValueError for unknown fields and seams."""
        unknown = set(data) - _PROFILE_FIELDS
        if unknown:
            raise ValueError(f"profile {source or data.get('name')}: unknown fields {sorted(unknown)}")
        raw_config = dict(data.get('config') or {})          # before placeholders are resolved (N2)
        inherited_literals: List[str] = []
        if data.get('extends'):
            parent_name = data['extends']
            if parent_name in _seen:
                raise ValueError(f'profile {data.get("name")}: circular extends ({" -> ".join(_seen + (parent_name,))})')
            parent = cls.load(parent_name, _seen=_seen + (data.get('name', '?'),))
            inherited_literals = [k for k in parent.literal_secrets if k not in (data.get('config') or {})]
            base = {'name': parent.name, 'provider': parent.provider, 'cloud': parent.cloud,
                    'description': parent.description, 'features': parent.features,
                    'recommends': parent.recommends, 'bindings': parent.bindings, 'config': parent.config}
            data = _merge(base, {k: v for k, v in data.items() if k != 'extends'})
        unknown_seams = set(data.get('bindings') or {}) - set(SEAMS)
        if unknown_seams:
            raise ValueError(f"profile {data.get('name')}: unknown seams {sorted(unknown_seams)}")
        literals = sorted(set(inherited_literals) | {
            k for k, v in raw_config.items()
            if k in E2A_CONFIG and E2A_CONFIG[k].secret and v not in (None, '') and not (
                isinstance(v, str) and _PLACEHOLDER.fullmatch(v.strip()))})
        return cls(name=data['name'], provider=data['provider'], cloud=data.get('cloud', ''),
                   description=data.get('description', ''), features=list(data.get('features') or []),
                   recommends=list(data.get('recommends') or []), bindings=dict(data.get('bindings') or {}),
                   config=_typed(_interpolate(dict(data.get('config') or {}))), source=source,
                   literal_secrets=literals)

    @classmethod
    def load(cls, name_or_path: str, _seen: tuple = ()) -> 'Profile':
        """Read a profile by its name, or from the path of a JSON or YAML file."""
        path = Path(name_or_path)
        if not path.suffix:
            path = _find(name_or_path)
        return cls.from_dict(_read(path), source=str(path), _seen=_seen)


# ------------------------------------------------------------------ bindings
class Bindings:
    """Lazily built seam objects, plus the profile's configuration layer."""

    def __init__(self, profile: Profile, factories: Mapping[str, Factory] = None,
                 overrides: Optional[Mapping[str, Any]] = None) -> None:
        factories = {**profile.bindings, **dict(factories or {})}
        unknown = set(factories) - set(SEAMS)
        if unknown:
            raise ValueError(f'profile {profile.name}: unknown seams {sorted(unknown)}')
        self.profile, self._factories = profile, factories
        overrides = dict(overrides or {})
        self._built: Dict[str, Any] = {k: v for k, v in overrides.items() if k in SEAMS}
        self._overrides = {k: v for k, v in overrides.items() if k not in SEAMS}
        self.warnings: List[str] = self.__unknown_keys()
        for w in self.warnings:
            _log.warning('profile %s: %s', self.profile.name, w)

    def __unknown_keys(self) -> List[str]:
        """v1.23.0 (E2A-020): config keys of the profile that E2A does not know, so their value has no
        effect. A project registers its own keys (register_config_key) before it loads the profile;
        verify() looks again. A provider package registers its keys when it is imported."""
        for target in self._factories.values():
            if isinstance(target, str) and _bindable(target.split(':')[0]):
                try:
                    importlib.import_module(target.split('.')[0].split(':')[0])
                except ImportError:                      # reported when the seam is built
                    pass
        return [f'config key {k!r} is not registered, so it has no effect (a typing error?)'
                for k in unknown_config_keys(self.profile.config)]

    def _layers(self) -> Dict[str, Any]:
        """What a bound object is constructed with: the overrides as the config layer and the
        profile as the layer below the environment."""
        return {**self._overrides, 'profile_settings': dict(self.profile.config)}

    def get(self, seam: str) -> Any:
        """The object bound to a seam, such as "llm_service", built on first use. None when the profile binds
        nothing there; KeyError for a name that is no seam."""
        if seam not in SEAMS:
            raise KeyError(seam)
        if seam not in self._built:
            factory = self._factories.get(seam)
            if factory is None:
                self._built[seam] = None
            else:
                target = _import(factory) if isinstance(factory, str) else factory
                build = getattr(target, 'from_config', None)
                self._built[seam] = build(self._layers()) if callable(build) else target(config=self._layers())
        return self._built[seam]

    def __getattr__(self, seam: str) -> Any:
        if seam in SEAMS:
            return self.get(seam)
        raise AttributeError(seam)

    def bound(self) -> List[str]:
        """The names of the seams that have a binding."""
        return [s for s in SEAMS if s in self._factories or self._built.get(s) is not None]

    def setting(self, key: str) -> Any:
        """A key as the bound objects see it (kwargs aside)."""
        return resolve_config(key, self._layers())

    def config(self, **extra: Any) -> Dict[str, Any]:
        """The config dict for BaseWorkflow.execute() / BaseAgent.run(): the overrides, the
        profile layer, and the bound engines E2A reads from config. `extra` is added last."""
        cfg = self._layers()
        for seam in _CONFIG_SEAMS:
            obj = self.get(seam) if seam in self.bound() else None
            if obj is not None:
                cfg[seam] = obj
        # v1.6.1: "@<seam>" in model_routes and scopes names a bound object (a route to the
        # delegated runtime, an agent scope that uses another llm service)
        if cfg.get('model_routes'):
            cfg['model_routes'] = [{k: self.__ref(v) for k, v in dict(r).items()} for r in cfg['model_routes']]
        if cfg.get('scopes'):
            cfg['scopes'] = {label: {k: self.__ref(v) for k, v in dict(o).items()}
                             for label, o in cfg['scopes'].items()}
        cfg.update(extra)
        return cfg

    def __ref(self, value: Any) -> Any:
        if isinstance(value, str) and value.startswith('@'):
            seam = value[1:]
            if seam not in SEAMS:
                raise ValueError(f'{value!r}: unknown seam (one of {", ".join(SEAMS)})')
            obj = self.get(seam)
            if obj is None:
                raise ValueError(f'{value!r}: the profile binds nothing to {seam}')
            return obj
        return value

    def verify(self, required: Optional[Iterable[str]] = None) -> Dict[str, List[str]]:
        """Build every bound seam and check the required capabilities (the argument, else the
        profile's `features`, else `required_capabilities`). Raises CapabilityError."""
        if required is None:
            required = self.profile.features or self.setting('required_capabilities') or []
        provided: Dict[str, List[str]] = {}
        for seam in self.bound():
            caps = capabilities_of(self.get(seam), self._layers())
            if caps:
                provided[seam] = sorted(caps)
        everything = [c for caps in provided.values() for c in caps]
        gaps = missing(required, everything)
        if gaps:
            raise CapabilityError(f"profile '{self.profile.name}' requires {gaps}, which none of its bindings "
                                  f"provides ({self.profile.provider}/{self.profile.cloud or '-'})")
        # v1.6.1: what the profile recommends but nothing provides is a warning, and the
        # embedding model and the vector index must agree on vector size
        self.warnings = [f'recommended capability {c!r} is not provided' for c in missing(self.profile.recommends, everything)]
        self.warnings += [f'secret {k!r} is a literal value in the profile: use ${{VAR}} or a secret store'
                          for k in self.profile.literal_secrets]
        for w in self.warnings:
            _log.warning('profile %s: %s', self.profile.name, w)
        self.warnings = self.__unknown_keys() + self.warnings        # logged when the profile was loaded
        if 'embedding_model' in self.bound() and 'vector_index' in self.bound():
            from .rag import check_dimensions
            check_dimensions(self.get('embedding_model'), self.get('vector_index'))
        return provided


def bindings_from_profile(profile: Union[None, str, Profile] = None, *,
                          overrides: Optional[Mapping[str, Any]] = None,
                          factories: Optional[Mapping[str, Factory]] = None,
                          verify: bool = False) -> Bindings:
    """profile: a Profile, a name or path, or None for E2A_PROVIDER_PROFILE.
    overrides: config keys (the config layer) and/or already-built seam objects.
    factories: classes or callables to bind in code (not restricted to registered packages)."""
    if not isinstance(profile, Profile):
        name = profile or resolve_config('provider_profile', dict(overrides or {}))
        if not name:
            raise ValueError('no profile: pass one or set E2A_PROVIDER_PROFILE')
        profile = Profile.load(name)
    bindings = Bindings(profile, factories, overrides)
    if verify:
        bindings.verify()
    return bindings
