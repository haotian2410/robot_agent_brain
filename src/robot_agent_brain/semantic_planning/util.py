import hashlib
import json
import time
from pathlib import Path


def ms(start):
    return round((time.perf_counter() - start) * 1000, 3)


def digest(value):
    data = (
        value
        if isinstance(value, bytes)
        else json.dumps(
            value, sort_keys=True, ensure_ascii=False, allow_nan=False
        ).encode()
    )
    return hashlib.sha256(data).hexdigest()


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))
