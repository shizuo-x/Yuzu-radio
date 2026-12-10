# ./discord-radio-bot-modular/core/votes.py
"""Per-station 👍/👎 votes cast from the Now Playing embed.

Local JSON store — no PocketBase schema change. Votes are surfaced in /stats and
used as a tie-breaker for failover ordering, so the catalog learns from the
server's own taste instead of only radio-browser's global votes.
"""

import json
import logging
import os
import tempfile
from typing import Dict

import config

logger = logging.getLogger('discord_bot.core.votes')

VOTES_FILE = os.path.join(config.DATA_DIR, 'station_votes.json')


def _key(name: str) -> str:
    return ' '.join((name or '').split()).casefold()


def _read() -> Dict[str, Dict]:
    try:
        if os.path.exists(VOTES_FILE):
            with open(VOTES_FILE, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if isinstance(data, dict):
                return {k: v for k, v in data.items() if isinstance(v, dict)}
    except (OSError, json.JSONDecodeError) as e:
        logger.warning(f"votes: could not read {VOTES_FILE}: {e}")
    return {}


def _write(data: Dict[str, Dict]) -> None:
    try:
        os.makedirs(os.path.dirname(VOTES_FILE) or '.', exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(VOTES_FILE) or '.', suffix='.tmp')
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=1, sort_keys=True)
        os.replace(tmp, VOTES_FILE)
    except OSError as e:
        logger.warning(f"votes: could not write {VOTES_FILE}: {e}")


def record_vote(station_name: str, direction: str) -> Dict[str, int]:
    """Adds an up/down vote. Returns the station's new totals."""
    key = _key(station_name)
    if not key:
        return {'up': 0, 'down': 0}
    data = _read()
    entry = data.get(key) or {'up': 0, 'down': 0, 'name': station_name}
    entry['name'] = station_name
    entry[direction] = int(entry.get(direction, 0)) + 1
    data[key] = entry
    _write(data)
    return {'up': int(entry.get('up', 0)), 'down': int(entry.get('down', 0))}


def score(station_name: str) -> int:
    entry = _read().get(_key(station_name)) or {}
    return int(entry.get('up', 0)) - int(entry.get('down', 0))


def totals() -> Dict[str, int]:
    data = _read()
    return {'stations': len(data),
            'up': sum(int(v.get('up', 0)) for v in data.values()),
            'down': sum(int(v.get('down', 0)) for v in data.values())}


def top(limit: int = 5) -> list:
    data = _read()
    ranked = sorted(data.values(), key=lambda v: int(v.get('up', 0)) - int(v.get('down', 0)),
                    reverse=True)
    return [(v.get('name', '?'), int(v.get('up', 0)) - int(v.get('down', 0)))
            for v in ranked[:limit]]
