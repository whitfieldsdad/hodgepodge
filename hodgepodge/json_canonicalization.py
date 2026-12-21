from typing import Any

import rfc8785
import hashlib


def canonicalize(o: Any) -> bytes:
    return rfc8785.dumps(o)


def canonicalize_and_get_sha256_hash(o: Any) -> str:
    c = canonicalize(o)
    return hashlib.sha256(c).hexdigest()
