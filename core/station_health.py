# ./discord-radio-bot-modular/core/station_health.py
"""Bot-local station health cache.

Why not PocketBase fields: adding `is_alive`/`last_checked` to the collection
needs a superuser schema migration, while the bot can keep this knowledge
locally with zero permissions and zero downtime.

Semantics:
  * A station is marked dead only after DEAD_AFTER_FAILS consecutive probe
    failures, so one flaky probe cannot blacklist a working station.
  * A single successful probe immediately clears the failure count.
  * The store is keyed by casefolded station NAME (the bot's natural key) and
    persisted to data/station_health.json with an atomic replace.

This module has no discord/aiohttp import at module scope for the pure logic, so
it is testable offline; `probe_url` takes the aiohttp session by argument.
"""

import json
import logging
import os
import tempfile
import time
from typing import Dict, Optional

import config

logger = logging.getLogger('discord_bot.core.station_health')

HEALTH_FILE = os.path.join(config.DATA_DIR, 'station_health.json')
DEAD_AFTER_FAILS = 2
PROBE_TIMEOUT = 6.0
PROBE_READ_BYTES = 1024

AUDIO_HINTS = ('audio/', 'mpegurl', 'octet-stream', 'ogg', 'aac', 'mpeg')


def health_key(name: str) -> str:
    """Normalises a station name into the cache key."""
    return ' '.join((name or '').split()).casefold()


class StationHealth:
    """Persistent per-station probe results."""

    def __init__(self, path: Optional[str] = None):
        self.path = path or HEALTH_FILE
        self.data: Dict[str, Dict] = {}
        self.load()

    # --- persistence -------------------------------------------------
    def load(self) -> None:
        try:
            if os.path.exists(self.path):
                with open(self.path, 'r', encoding='utf-8') as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    self.data = {k: v for k, v in loaded.items() if isinstance(v, dict)}
                else:
                    self.data = {}
            else:
                self.data = {}
        except (OSError, json.JSONDecodeError) as e:
            logger.warning(f"station_health: could not read {self.path}: {e}")
            self.data = {}

    def save(self) -> None:
        """Atomic write: a crash mid-write must not corrupt the cache."""
        try:
            os.makedirs(os.path.dirname(self.path) or '.', exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=os.path.dirname(self.path) or '.', suffix='.tmp')
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                json.dump(self.data, f, indent=1, sort_keys=True)
            os.replace(tmp, self.path)
        except OSError as e:
            logger.warning(f"station_health: could not write {self.path}: {e}")

    # --- mutation ----------------------------------------------------
    def mark_ok(self, name: str) -> None:
        key = health_key(name)
        if not key:
            return
        self.data[key] = {'ok': True, 'fails': 0, 'checked': int(time.time())}

    def mark_fail(self, name: str) -> int:
        """Records a failure; returns the new consecutive-failure count."""
        key = health_key(name)
        if not key:
            return 0
        entry = self.data.get(key) or {}
        fails = int(entry.get('fails', 0)) + 1
        self.data[key] = {'ok': fails < DEAD_AFTER_FAILS, 'fails': fails,
                          'checked': int(time.time())}
        return fails

    def record(self, name: str, alive: bool) -> None:
        if alive:
            self.mark_ok(name)
        else:
            self.mark_fail(name)

    # --- queries -----------------------------------------------------
    def is_dead(self, name: str) -> bool:
        entry = self.data.get(health_key(name))
        if not entry:
            return False
        return (not entry.get('ok', True)) and int(entry.get('fails', 0)) >= DEAD_AFTER_FAILS

    def fail_count(self, name: str) -> int:
        return int((self.data.get(health_key(name)) or {}).get('fails', 0))

    def last_checked(self, name: str) -> Optional[int]:
        return (self.data.get(health_key(name)) or {}).get('checked')

    def dead_names(self) -> list:
        return [k for k, v in self.data.items()
                if (not v.get('ok', True)) and int(v.get('fails', 0)) >= DEAD_AFTER_FAILS]

    def stats(self) -> Dict[str, int]:
        total = len(self.data)
        dead = len(self.dead_names())
        alive = sum(1 for v in self.data.values() if v.get('ok'))
        return {'known': total, 'alive': alive, 'dead': dead}

    def stalest(self, names, limit: int) -> list:
        """Returns up to `limit` names that need probing, oldest check first.

        Never-probed stations sort first (checked=0).
        """
        def age(n):
            return int((self.data.get(health_key(n)) or {}).get('checked', 0))
        return sorted(names, key=age)[:limit]


async def probe_url(session, url: str, timeout: float = PROBE_TIMEOUT) -> bool:
    """Returns True when `url` answers with something audio-like.

    Uses a ranged GET so a probe costs ~1 KB, not a whole stream, and never
    raises: every failure mode becomes False.
    """
    if not url or not url.startswith(('http://', 'https://')):
        return False
    try:
        import aiohttp
        headers = {'Range': f'bytes=0-{PROBE_READ_BYTES - 1}',
                   'Icy-MetaData': '0',
                   'User-Agent': 'YuzuRadio/1.0 (+probe)'}
        async with session.get(url, headers=headers, allow_redirects=True,
                               timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
            if resp.status >= 400:
                return False
            ctype = (resp.headers.get('Content-Type') or '').lower()
            chunk = await resp.content.read(PROBE_READ_BYTES)
            if not chunk:
                return False
            if any(h in ctype for h in AUDIO_HINTS):
                return True
            # Unknown/absent content type: accept anything that is really streaming
            return len(chunk) >= 64
    except Exception as e:  # noqa: BLE001 — a probe must never propagate
        logger.debug(f"probe failed for {url[:80]}: {e}")
        return False
