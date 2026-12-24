"""Does the address of a call belong to a configured target? (v1.14.0, E2A-050)

A credential goes only to the server it was configured for. Comparing the two addresses as text also
accepts 'https://api.partner.example.attacker.test' and 'https://api.partner.example@attacker.test' for
'https://api.partner.example', so scheme, host, port and path are compared one by one."""
import re
from typing import Iterable, Optional
from urllib.parse import unquote, urlsplit

__all__ = ['target_matches', 'best_target']

_PORTS = {'http': 80, 'https': 443, 'ws': 80, 'wss': 443}
_UNSAFE = re.compile(r'[\s\\\x00-\x1f\x7f]')


def _parts(address: str):
    """(scheme, host, port, path segments), or None for an address that two readers could take differently."""
    if _UNSAFE.search(address):
        return None
    try:
        url = urlsplit(address)
        port = url.port
    except ValueError:
        return None
    if not url.scheme or not url.hostname or '@' in url.netloc:
        return None
    segments = [s for s in unquote(url.path).split('/') if s]
    if '..' in segments or '\\' in unquote(url.path):
        return None
    return url.scheme.lower(), url.hostname.lower().rstrip('.'), port or _PORTS.get(url.scheme.lower()), segments


def target_matches(target: str, address: str) -> bool:
    """True when `address` is `target` or lies below it: the same scheme, host and port, and the target's
    path up to a '/'. An empty target matches nothing."""
    wanted, given = _parts(str(target or '')), _parts(str(address or ''))
    if wanted is None or given is None:
        return False
    return wanted[:3] == given[:3] and given[3][:len(wanted[3])] == wanted[3]


def best_target(targets: Iterable[str], address: str) -> Optional[str]:
    """The most specific configured target that the address belongs to."""
    matches = [t for t in targets if target_matches(t, address)]
    return max(matches, key=lambda t: len(_parts(t)[3])) if matches else None
