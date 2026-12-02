"""Polite, disk-cached HTTP client for external taxonomic sources.

Successful responses (2xx, including WoRMS's 204 "no content" and 206 "multiple matches") and
404s are written to the cache, so re-runs and tests never hit the remote service again unless
`refresh=True`. Rate-limit and server errors are never cached.
"""

import hashlib
import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlencode

import requests
from django.conf import settings

logger = logging.getLogger(__name__)

USER_AGENT = "MERMAID-fieldguide-poc (admin@datamermaid.org)"
RETRIES = 3  # attempts per request for timeouts, connection errors, 429 and 5xx
RETRY_WAIT = 5  # seconds, multiplied by the attempt number (or Retry-After when given)


class FetchError(Exception):
    """A request the caller can't do without failed; the command skips that attribute."""


DEFAULT_CACHE_DIR = Path(settings.BASE_DIR) / ".fieldguide_cache"


@dataclass
class CachedResponse:
    url: str
    status_code: int
    content_type: str
    content: bytes
    from_cache: bool = False

    @property
    def text(self):
        return self.content.decode("utf-8", errors="replace")

    def json(self):
        if not self.content.strip():
            return None
        return json.loads(self.content)

    @property
    def ok(self):
        return 200 <= self.status_code < 300


def build_url(url, params=None):
    if not params:
        return url
    return f"{url}?{urlencode(params, doseq=True)}"


class PoliteClient:
    def __init__(self, cache_dir=None, min_interval=1.0, refresh=False, offline=False, timeout=60):
        self.cache_dir = Path(cache_dir or DEFAULT_CACHE_DIR)
        self.min_interval = min_interval
        self.refresh = refresh
        self.offline = offline
        self.timeout = timeout
        self._last_request = 0.0
        self.session = requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT
        self.network_requests = 0
        self.cache_hits = 0

    def _paths(self, url):
        key = hashlib.sha256(url.encode()).hexdigest()
        base = self.cache_dir / key[:2] / key
        return base.with_suffix(".json"), base.with_suffix(".body")

    def _read_cache(self, url):
        meta_path, body_path = self._paths(url)
        if not (meta_path.exists() and body_path.exists()):
            return None
        meta = json.loads(meta_path.read_text())
        return CachedResponse(
            url=meta["url"],
            status_code=meta["status_code"],
            content_type=meta.get("content_type", ""),
            content=body_path.read_bytes(),
            from_cache=True,
        )

    def _write_cache(self, resp):
        meta_path, body_path = self._paths(resp.url)
        meta_path.parent.mkdir(parents=True, exist_ok=True)
        body_path.write_bytes(resp.content)
        meta_path.write_text(
            json.dumps(
                {
                    "url": resp.url,
                    "status_code": resp.status_code,
                    "content_type": resp.content_type,
                    "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                },
                indent=1,
            )
        )

    def _throttle(self):
        wait = self.min_interval - (time.monotonic() - self._last_request)
        if wait > 0:
            time.sleep(wait)
        self._last_request = time.monotonic()

    def get(self, url, params=None):
        full_url = build_url(url, params)
        if not self.refresh:
            cached = self._read_cache(full_url)
            if cached is not None:
                self.cache_hits += 1
                return cached
        if self.offline:
            raise FetchError(f"Not in cache (offline mode): {full_url}")

        for attempt in range(1, RETRIES + 1):
            self._throttle()
            self.network_requests += 1
            logger.debug("GET %s (attempt %s)", full_url, attempt)
            try:
                r = self.session.get(full_url, timeout=self.timeout)
            except requests.RequestException as e:
                logger.warning("GET %s failed: %s", full_url, e)
                resp = CachedResponse(full_url, 0, "", str(e).encode())
                wait = RETRY_WAIT * attempt
            else:
                resp = CachedResponse(
                    url=full_url,
                    status_code=r.status_code,
                    content_type=r.headers.get("Content-Type", ""),
                    content=r.content,
                )
                if resp.ok or r.status_code == 404:
                    self._write_cache(resp)
                    return resp
                if r.status_code != 429 and r.status_code < 500:
                    return resp
                retry_after = r.headers.get("Retry-After", "")
                wait = int(retry_after) if retry_after.isdigit() else RETRY_WAIT * attempt
            if attempt < RETRIES:
                time.sleep(wait)
        return resp  # not ok (status 0 = network error); never cached
