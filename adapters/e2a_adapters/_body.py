"""One way to read a message body, for every broker (v1.14.0, E2A-047)."""
import json
from typing import Any, Dict, Tuple


def decode_body(raw: Any) -> Tuple[Dict[str, Any], Dict[str, str]]:
    """(body, extra attributes) of one delivered message. A body that is not a JSON
    object must not stop the other messages of its batch: it becomes {'_raw': text}, and the attribute
    e2a_body_error says why. Every broker adapter reads bodies through this one function."""
    try:
        text = raw if isinstance(raw, str) else bytes(raw or b'').decode('utf-8')
    except (UnicodeDecodeError, TypeError, ValueError) as e:
        text = bytes(raw).decode('utf-8', errors='replace') if isinstance(raw, (bytes, bytearray)) else str(raw)
        return {'_raw': text}, {'e2a_body_error': f'not UTF-8: {e}'[:200]}
    try:
        body = json.loads(text)
        if not isinstance(body, dict):
            raise ValueError('the body is JSON but not an object')
        return body, {}
    except (ValueError, RecursionError) as e:
        return {'_raw': text}, {'e2a_body_error': str(e)[:200]}
