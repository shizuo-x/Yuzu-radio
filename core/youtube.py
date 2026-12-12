# ./discord-radio-bot-modular/core/youtube.py
"""YouTube audio resolution through the `yt-dlp` CLI.

Why the CLI rather than importing yt_dlp: extractors break constantly and the
image's CLI is what gets patched on rebuild; shelling out also keeps a crashed
extractor from taking the bot's event loop down with it.

`resolve()` returns the *direct* googlevideo URL plus metadata. Those URLs are
time-limited and IP-bound, so they are good for immediate playback (or a quick
reconnect) but must never be persisted or reused much later.
"""

import json
import logging
import shutil
import subprocess
from typing import Optional
from urllib.parse import urlsplit

logger = logging.getLogger('discord_bot.core.youtube')

YTDLP_BIN = shutil.which('yt-dlp') or 'yt-dlp'
DEFAULT_TIMEOUT = 60

YT_HOSTS = {
    'youtube.com', 'www.youtube.com', 'm.youtube.com', 'music.youtube.com',
    'youtu.be', 'www.youtu.be', 'youtube-nocookie.com', 'www.youtube-nocookie.com',
}

# user-facing fragments: (needle in stderr, message)
_ERROR_HINTS = (
    ('Sign in to confirm', "YouTube wants a sign-in check for this video — try another link."),
    ('Private video', "That video is private."),
    ('Video unavailable', "YouTube says that video is unavailable."),
    ('This video is not available', "That video isn't available in this region."),
    ('age-restricted', "That video is age-restricted and can't be played."),
    ('Incomplete YouTube ID', "That YouTube link is malformed."),
    ('is not a valid URL', "That doesn't look like a link I can resolve."),
    ('No such file or directory', "yt-dlp isn't installed in this image."),
)


class YouTubeError(Exception):
    """Raised with a message that is safe to show in Discord."""


def is_youtube_url(text: str) -> bool:
    """True only for real YouTube hosts (rejects lookalikes like youtube.com.evil.tld)."""
    if not text or not text.strip():
        return False
    try:
        parts = urlsplit(text.strip())
    except ValueError:
        return False
    if parts.scheme not in ('http', 'https'):
        return False
    host = (parts.netloc or '').lower().split('@')[-1].split(':')[0]
    return host in YT_HOSTS


def build_target(text: str) -> str:
    """A YouTube link is used as-is; anything else becomes a top-1 search."""
    target = (text or '').strip()
    return target if is_youtube_url(target) else f"ytsearch1:{target}"


def format_duration(seconds) -> str:
    """213 -> '3:33', 3723 -> '1:02:03'. Empty string when unknown."""
    try:
        total = int(float(seconds))
    except (TypeError, ValueError):
        return ''
    if total <= 0:
        return ''
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def friendly_error(stderr: str) -> str:
    """Maps yt-dlp noise onto a sentence a person can act on."""
    blob = (stderr or '')
    for needle, message in _ERROR_HINTS:
        if needle.lower() in blob.lower():
            return message
    last = [line.strip() for line in blob.splitlines() if line.strip()]
    tail = last[-1][:200] if last else 'yt-dlp failed with no output.'
    return f"YouTube extraction failed: {tail}"


def parse_info(payload: str) -> dict:
    """Turns one `yt-dlp -j` JSON object into the fields playback needs."""
    if not payload or not payload.strip():
        raise YouTubeError("YouTube returned nothing for that link.")
    try:
        data = json.loads(payload)
    except json.JSONDecodeError:
        # `-j` can emit several objects (e.g. a playlist entry); take the last one
        candidates = [line for line in payload.splitlines() if line.strip().startswith('{')]
        if not candidates:
            raise YouTubeError("Couldn't parse yt-dlp's output.")
        try:
            data = json.loads(candidates[-1])
        except json.JSONDecodeError:
            raise YouTubeError("Couldn't parse yt-dlp's output.")

    url = (data.get('url') or '').strip()
    if not url:
        # A merged/requested format keeps its URL under requested_downloads
        requested = data.get('requested_downloads') or []
        if requested and isinstance(requested[0], dict):
            url = (requested[0].get('url') or '').strip()
    if not url:
        raise YouTubeError("yt-dlp found the video but returned no playable audio URL.")

    return {
        'title': (data.get('title') or 'YouTube audio').strip(),
        'url': url,
        'duration': data.get('duration'),
        'is_live': bool(data.get('is_live')),
        'webpage_url': data.get('webpage_url') or '',
        'uploader': data.get('uploader') or '',
    }


def video_url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"


def probe_target(target: str, limit: int = 50, timeout: int = 90) -> dict:
    """Classifies a link/search without downloading anything.

    Returns {'kind': 'video'|'playlist', 'title': str, 'entries': [{id, title, url, duration}]}.
    Flat-playlist keeps this fast: one request, no per-video extraction.
    """
    cmd = [
        YTDLP_BIN, '--dump-single-json', '--flat-playlist', '--yes-playlist',
        '--no-warnings', '--socket-timeout', '15', build_target(target),
    ]
    logger.info(f"yt-dlp probe: {target[:100]}")
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        raise YouTubeError("yt-dlp isn't installed in this image.")
    except subprocess.TimeoutExpired:
        raise YouTubeError("YouTube took too long to answer — try again.")

    if proc.returncode != 0:
        logger.warning(f"yt-dlp probe failed rc={proc.returncode}: {(proc.stderr or '')[-300:]}")
        raise YouTubeError(friendly_error(proc.stderr))

    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        raise YouTubeError("Couldn't parse yt-dlp's playlist output.")

    entries = []
    if data.get('_type') == 'playlist' or data.get('entries'):
        for item in (data.get('entries') or []):
            if not item or not item.get('id'):
                continue
            entries.append({
                'id': item['id'],
                'title': (item.get('title') or 'Untitled').strip(),
                'url': item.get('url') if str(item.get('url') or '').startswith('http') else video_url(item['id']),
                'duration': item.get('duration'),
            })
            if len(entries) >= limit:
                break
        if not entries:
            raise YouTubeError("That playlist appears to be empty.")
        return {'kind': 'playlist',
                'title': (data.get('title') or 'Playlist').strip(),
                'entries': entries}

    if not data.get('id'):
        raise YouTubeError("YouTube returned no video for that link.")
    entry = {
        'id': data['id'],
        'title': (data.get('title') or 'YouTube audio').strip(),
        'url': video_url(data['id']),
        'duration': data.get('duration'),
    }
    return {'kind': 'video', 'title': entry['title'], 'entries': [entry]}


def resolve(text: str, timeout: int = DEFAULT_TIMEOUT) -> dict:
    """Resolves a link or search text into {title, url, duration, is_live, ...}."""
    target = build_target(text)
    cmd = [
        YTDLP_BIN, '-j', '--no-playlist', '--no-warnings', '--no-progress',
        '--socket-timeout', '15', '-f', 'bestaudio/best', target,
    ]
    logger.info(f"yt-dlp resolve: {target[:100]}")
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        raise YouTubeError("yt-dlp isn't installed in this image.")
    except subprocess.TimeoutExpired:
        raise YouTubeError("YouTube took too long to answer — try again.")

    if proc.returncode != 0:
        logger.warning(f"yt-dlp failed rc={proc.returncode}: {(proc.stderr or '')[-400:]}")
        raise YouTubeError(friendly_error(proc.stderr))

    info = parse_info(proc.stdout)
    logger.info(f"yt-dlp resolved '{info['title'][:60]}' "
                f"(duration={info['duration']}, live={info['is_live']})")
    return info
