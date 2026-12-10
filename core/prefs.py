# ./discord-radio-bot-modular/core/prefs.py
"""Per-user listening memory.

Feeds the AI assistant ("play my usual") and powers /fav suggestions. Small,
bot-local JSON — no schema changes, no extra services.
"""

import json
import logging
import os
import tempfile
import time
from typing import Dict, List

import config

logger = logging.getLogger('discord_bot.core.prefs')

PREFS_FILE = os.path.join(config.DATA_DIR, 'user_prefs.json')
MAX_RECENT = 8


def _path() -> str:
    return PREFS_FILE


def _read() -> Dict[str, Dict]:
    try:
        if os.path.exists(_path()):
            with open(_path(), 'r', encoding='utf-8') as f:
                data = json.load(f)
            if isinstance(data, dict):
                return {str(k): v for k, v in data.items() if isinstance(v, dict)}
    except (OSError, json.JSONDecodeError) as e:
        logger.warning(f"prefs: could not read {_path()}: {e}")
    return {}


def _write(data: Dict[str, Dict]) -> None:
    try:
        os.makedirs(os.path.dirname(_path()) or '.', exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(_path()) or '.', suffix='.tmp')
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=1, sort_keys=True)
        os.replace(tmp, _path())
    except OSError as e:
        logger.warning(f"prefs: could not write {_path()}: {e}")


def record_play(user_id, station_name: str) -> None:
    """Remembers that `user_id` played `station_name` (most recent first, deduped)."""
    if not station_name:
        return
    data = _read()
    uid = str(user_id)
    entry = data.get(uid) or {}
    recent: List[str] = [s for s in entry.get('recent', []) if isinstance(s, str)]
    recent = [s for s in recent if s.casefold() != station_name.casefold()]
    recent.insert(0, station_name)
    counts = entry.get('counts') or {}
    if isinstance(counts, dict):
        counts[station_name] = int(counts.get(station_name, 0)) + 1
    data[uid] = {'recent': recent[:MAX_RECENT],
                 'counts': dict(sorted(counts.items(), key=lambda kv: -kv[1])[:20]),
                 'updated': int(time.time())}
    _write(data)


def recent_for(user_id) -> List[str]:
    entry = _read().get(str(user_id)) or {}
    return [s for s in entry.get('recent', []) if isinstance(s, str)]


def favourite_for(user_id) -> str:
    """Most-played station name for this user, or ''."""
    entry = _read().get(str(user_id)) or {}
    counts = entry.get('counts') or {}
    if not isinstance(counts, dict) or not counts:
        return ''
    return max(counts.items(), key=lambda kv: kv[1])[0]


def summary_for(user_id) -> str:
    """One-line taste summary for the AI system prompt ('' when unknown)."""
    recent = recent_for(user_id)
    if not recent:
        return ''
    top = favourite_for(user_id)
    bits = []
    if top:
        bits.append(f"most played: {top}")
    others = [s for s in recent[:3] if s.casefold() != top.casefold()]
    if others:
        bits.append("recently: " + ", ".join(others))
    return "; ".join(bits)
