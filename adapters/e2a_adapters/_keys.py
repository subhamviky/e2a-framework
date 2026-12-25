"""How a tenant or table name and a key become one stored key (v1.16.0, E2A-061).

Without '#' in the name the form is the one of every earlier version, ``IDEM#<tenant>#<key>``, byte for
byte. A name that contains '#' could end where another tenant's key begins, so it has a form of its own:
``IDEM2#<name, with % as %25 and # as %23>#<key>``. No name without '#' can produce it.

A record that an earlier version stored in the old form for a name with '#' cannot be told apart from
another name's record. It is therefore never read as this name's: see may_be_ours().
"""
from typing import Any, Dict, Mapping, Optional, Tuple

SCOPE = 'key_scope'                # on a record in the old form whose key contains '#': the name it belongs to


class RecoveryRequired(RuntimeError):
    """A row in the old key form may belong to this table or to another one: a person has to decide."""


def scoped_key(kind: str, name: Any, key: Any) -> Tuple[str, str, Optional[str]]:
    """(kind, the rest of the key, the rest of the old form when the name has a new one)."""
    name, key = str(name), str(key)
    if '#' not in name:
        return kind, f'{name}#{key}', None
    return f'{kind}2', f"{name.replace('%', '%25').replace('#', '%23')}#{key}", f'{name}#{key}'


def scope_mark(name: Any, key: Any) -> Dict[str, str]:
    """The field that says whose record this is, only where the key alone would not."""
    return {SCOPE: str(name)} if '#' in str(key) and '#' not in str(name) else {}


def may_be_ours(old: Optional[Mapping[str, Any]], expired: bool = False) -> bool:
    """Does this old-form record stand in the way of a name with '#'? Not when it says that it belongs to
    another name, and not after its explicit expiry."""
    return bool(old) and SCOPE not in old and not expired


def row_in_doubt(name: Any, key: Any) -> RecoveryRequired:
    return RecoveryRequired(
        f'RECOVERY_REQUIRED: row {str(key)!r} of table {str(name)!r} exists only in the key form used before '
        'e2a-adapters 1.16.0, which another table can share. Move it to the new form if it is this table\'s '
        '(adapters/README.md, "Names that contain #")')
