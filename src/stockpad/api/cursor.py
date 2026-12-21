"""Opaque page cursors for list endpoints (keyset pagination, not offsets).

A cursor carries what the next page needs to continue exactly where the last one stopped: the
filters it was made for, the window it was read over and the sort key of the last item shown.
Pinning the window (`as_of` included) keeps the pages of one listing consistent while new rows
arrive; those show up on the first page the next time it is fetched.
"""

import base64
import binascii
import json
from typing import Any

from fastapi import HTTPException


def encode_cursor(fields: dict[str, Any]) -> str:
    raw = json.dumps(fields, separators=(",", ":"), sort_keys=True).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str) -> dict[str, Any]:
    """The cursor's fields; a cursor that cannot be read is the caller's mistake (400)."""
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        fields = json.loads(raw)
    except (binascii.Error, ValueError) as e:
        raise HTTPException(400, "unreadable cursor; start again without one") from e
    if not isinstance(fields, dict):
        raise HTTPException(400, "unreadable cursor; start again without one")
    return fields
