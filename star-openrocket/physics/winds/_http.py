"""Cached GETs. A published analysis or sounding never changes, so a cache
hit is final; a failed fetch raises and caches nothing."""

import hashlib
import os
import time
import urllib.error
import urllib.request

from physics.winds import CACHE

UA = "star-openrocket-dispersion/1 (research; landing dispersion)"


def get(url, headers=None, cache=True, timeout=120, retries=3):
    path = None
    if cache:
        key = hashlib.sha256((url + repr(sorted((headers or {}).items()))).encode()).hexdigest()
        path = os.path.join(CACHE, "http", key[:2], key)
        if os.path.exists(path):
            with open(path, "rb") as f:
                return f.read()
    h = {"User-Agent": UA}
    h.update(headers or {})
    last = None
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=h),
                                        timeout=timeout) as r:
                data = r.read()
            break
        except urllib.error.HTTPError as e:
            if 400 <= e.code < 500 and e.code != 429:
                raise
            last = e
        except (urllib.error.URLError, TimeoutError) as e:
            last = e
        if attempt == retries:
            raise last
        time.sleep(2 ** attempt)
    if path:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".part"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    return data
