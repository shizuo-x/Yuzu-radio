# ./discord-radio-bot-modular/core/ytcache.py
"""LRU MP3 cache for YouTube audio.

Design:
  * One file per video: `<video_id>.mp3`, written by yt-dlp's own mp3
    post-processing (ffmpeg is already in the image — no third-party converter).
  * Cache hit = instant playback, no network.
  * Bounded by bytes (`YT_CACHE_MAX_BYTES`, default 10 GiB) and age
    (`YT_CACHE_MAX_AGE_DAYS`), evicting least-recently-used first.
  * `protect` ids are never evicted (the track playing right now / next up).

`download_mp3` is blocking and meant to run in a worker thread.
"""

import logging
import os
import re
import threading
import time
from typing import Iterable, Optional

import config

logger = logging.getLogger('discord_bot.core.ytcache')

CACHE_DIR = os.environ.get('YT_CACHE_DIR') or os.path.join(config.DATA_DIR, 'ytcache')
MAX_BYTES = int(os.environ.get('YT_CACHE_MAX_BYTES') or 10 * 1024 ** 3)
MAX_AGE_DAYS = float(os.environ.get('YT_CACHE_MAX_AGE_DAYS') or 30)
DEFAULT_TIMEOUT = 900  # seconds per download

YTDLP_BIN = os.environ.get('YTDLP_BIN') or 'yt-dlp'

_PCT_RE = re.compile(r'\[download\]\s+(\d+(?:\.\d+)?)%')
_SAFE_RE = re.compile(r'[^A-Za-z0-9_-]')

_evict_lock = threading.Lock()


def safe_id(video_id: str) -> str:
    """Video ids are [A-Za-z0-9_-]; anything else is stripped (no path escapes)."""
    cleaned = _SAFE_RE.sub('', (video_id or '').strip())
    return cleaned or 'unknown'


def path_for(video_id: str) -> str:
    return os.path.join(CACHE_DIR, f"{safe_id(video_id)}.mp3")


def is_cached(video_id: str) -> bool:
    try:
        p = path_for(video_id)
        return os.path.exists(p) and os.path.getsize(p) > 0
    except OSError:
        return False


def touch(video_id: str) -> None:
    """Marks a cache hit as recently used so LRU keeps it."""
    try:
        os.utime(path_for(video_id), None)
    except OSError:
        pass


def _entries() -> list:
    """[(path, size, mtime)] for every cached mp3."""
    try:
        names = os.listdir(CACHE_DIR)
    except OSError:
        return []
    out = []
    for name in names:
        if not name.endswith('.mp3'):
            continue
        p = os.path.join(CACHE_DIR, name)
        try:
            st = os.stat(p)
        except OSError:
            continue
        out.append((p, st.st_size, st.st_mtime))
    return out


def total_bytes() -> int:
    return sum(size for _, size, _ in _entries())


def stats() -> dict:
    entries = _entries()
    return {
        'count': len(entries),
        'bytes': sum(s for _, s, _ in entries),
        'max_bytes': MAX_BYTES,
        'dir': CACHE_DIR,
    }


def enforce(protect: Iterable[str] = ()) -> list:
    """Evicts oldest files until under the size cap (and past the age cap).

    Returns the list of deleted paths. `protect` = video ids to keep regardless.
    """
    keep = {f"{safe_id(v)}.mp3" for v in (protect or ())}
    deleted = []
    now = time.time()

    with _evict_lock:
        entries = _entries()
        # 1) age-based expiry
        for path, _size, mtime in entries:
            if os.path.basename(path) in keep:
                continue
            if MAX_AGE_DAYS > 0 and (now - mtime) > MAX_AGE_DAYS * 86400:
                if _unlink(path):
                    deleted.append(path)
        # 2) size cap, oldest first
        entries = [e for e in _entries() if os.path.basename(e[0]) not in keep]
        total = total_bytes()
        for path, size, _mtime in sorted(entries, key=lambda e: e[2]):
            if total <= MAX_BYTES:
                break
            if _unlink(path):
                deleted.append(path)
                total -= size

    if deleted:
        logger.info(f"ytcache: evicted {len(deleted)} file(s); "
                    f"{total_bytes() // 1024 // 1024} MiB now cached")
    return deleted


def _unlink(path: str) -> bool:
    try:
        os.remove(path)
        return True
    except OSError:
        return False


def _cleanup_partials(video_id: str) -> None:
    """Removes `#id.*` leftovers from a failed download (never touches the .mp3)."""
    vid = safe_id(video_id)
    try:
        names = os.listdir(CACHE_DIR)
    except OSError:
        return
    for name in names:
        if name.startswith(f"{vid}.") and not name.endswith('.mp3'):
            _unlink(os.path.join(CACHE_DIR, name))
        elif name.startswith(f".{vid}."):
            _unlink(os.path.join(CACHE_DIR, name))


def download_mp3(video_id: str, source_url: str, on_progress=None,
                 timeout: int = DEFAULT_TIMEOUT) -> str:
    """Downloads `source_url` to `<CACHE_DIR>/<id>.mp3` and returns the path.

    Blocking. `on_progress(percent: float)` is called as yt-dlp reports progress.
    Raises RuntimeError with a Discord-safe message on failure.
    """
    os.makedirs(CACHE_DIR, exist_ok=True)
    vid = safe_id(video_id)
    target = path_for(vid)

    if is_cached(vid):
        touch(vid)
        logger.info(f"ytcache: hit for {vid}")
        return target

    # Make room first so a 10 GiB cache never overshoots by a whole album.
    enforce(protect={vid})

    out_template = os.path.join(CACHE_DIR, f"{vid}.%(ext)s")
    cmd = [
        YTDLP_BIN,
        '-x', '--audio-format', 'mp3', '--audio-quality', '0',
        '--no-playlist', '--no-warnings', '--newline',
        '--socket-timeout', '15',
        '-o', out_template,
        source_url,
    ]
    logger.info(f"ytcache: downloading {vid} -> {target}")

    import subprocess
    tail = []
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, bufsize=1)
    except FileNotFoundError:
        raise RuntimeError("yt-dlp isn't installed in this image.")

    started = time.time()
    try:
        for line in proc.stdout or []:
            line = line.rstrip()
            if not line:
                continue
            tail.append(line)
            del tail[:-6]
            match = _PCT_RE.search(line)
            if match and on_progress:
                try:
                    on_progress(float(match.group(1)))
                except Exception:
                    pass
            if time.time() - started > timeout:
                proc.kill()
                _cleanup_partials(vid)
                raise RuntimeError("Download took too long — try a shorter video.")
        proc.wait(timeout=30)
    finally:
        try:
            if proc.poll() is None:
                proc.kill()
        except Exception:
            pass

    if proc.returncode != 0 or not is_cached(vid):
        if on_progress:
            try:
                on_progress(0.0)
            except Exception:
                pass
        _cleanup_partials(vid)
        detail = next((l for l in reversed(tail) if 'ERROR' in l.upper()), tail[-1] if tail else '')
        raise RuntimeError(f"YouTube download failed{': ' + detail[:160] if detail else ''}")

    touch(vid)
    logger.info(f"ytcache: stored {vid} ({os.path.getsize(target) // 1024} KiB)")
    # Trim again in case this file pushed the cache over the cap.
    enforce(protect={vid})
    return target
