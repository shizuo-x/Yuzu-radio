"""Independent tests for the /yt YouTube cog (no network, no Discord connection).

Run:  python tests/test_youtube.py    (exit 0 = all pass)
"""
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import json  # noqa: E402

from core.youtube import (  # noqa: E402
    YouTubeError, build_target, format_duration, friendly_error,
    is_youtube_url, parse_info,
)
from cogs.youtube import YouTube  # noqa: E402

PASS, FAIL = [], []


def ok(cond, label):
    (PASS if cond else FAIL).append(label)
    print(("PASS" if cond else "FAIL") + f"  {label}")


# ---------------------------------------------------------------- URL detection
ok(is_youtube_url('https://www.youtube.com/watch?v=dQw4w9WgXcQ'), 'accepts watch URLs')
ok(is_youtube_url('https://youtu.be/dQw4w9WgXcQ'), 'accepts youtu.be short links')
ok(is_youtube_url('https://music.youtube.com/watch?v=abc'), 'accepts YouTube Music')
ok(is_youtube_url('https://m.youtube.com/watch?v=abc'), 'accepts mobile YouTube')
ok(is_youtube_url('https://www.youtube.com/shorts/abc123'), 'accepts Shorts')
ok(is_youtube_url('https://www.youtube-nocookie.com/embed/abc'), 'accepts nocookie embeds')
ok(not is_youtube_url('https://youtube.com.evil.tld/watch?v=1'), 'rejects lookalike domains')
ok(not is_youtube_url('https://vimeo.com/12345'), 'rejects non-YouTube hosts')
ok(not is_youtube_url('lofi hip hop radio'), 'rejects plain search text')
ok(not is_youtube_url(''), 'rejects empty input')
ok(not is_youtube_url('ftp://youtube.com/x'), 'rejects non-http schemes')

# ---------------------------------------------------------------- target building
ok(build_target('https://youtu.be/abc') == 'https://youtu.be/abc', 'links pass through untouched')
ok(build_target('  lofi beats  ') == 'ytsearch1:lofi beats', 'search text becomes a top-1 search')
ok(build_target('https://youtube.com/watch?v=1').startswith('https://'),
   'search prefix is never applied to real links')

# ---------------------------------------------------------------- duration formatting
ok(format_duration(213) == '3:33', 'formats minutes:seconds')
ok(format_duration(3723) == '1:02:03', 'formats hours:minutes:seconds')
ok(format_duration(59) == '0:59', 'pads seconds')
ok(format_duration(None) == '', 'unknown duration is empty')
ok(format_duration('garbage') == '', 'bad duration is empty')
ok(format_duration(0) == '', 'zero duration is empty')
ok(format_duration(213.9) == '3:33', 'floats are truncated, not rounded up')

# ---------------------------------------------------------------- error mapping
ok('sign-in' in friendly_error('ERROR: Sign in to confirm your age').lower(),
   'maps the sign-in wall to a readable message')
ok('private' in friendly_error('ERROR: Private video').lower(), 'maps private video')
ok('unavailable' in friendly_error('ERROR: Video unavailable').lower(), 'maps unavailable')
ok(friendly_error('some random failure').startswith('YouTube extraction failed'),
   'falls back to the raw tail for unknown errors')

# ---------------------------------------------------------------- info parsing
sample = {
    "title": "Rick Astley - Never Gonna Give You Up",
    "url": "https://rr2---sn-x.googlevideo.com/videoplayback?x=1",
    "duration": 213, "is_live": False, "uploader": "Rick Astley",
    "webpage_url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
}
info = parse_info(json.dumps(sample))
ok(info['title'].startswith('Rick Astley'), 'parses the title')
ok(info['url'].startswith('https://rr2'), 'parses the direct audio URL')
ok(info['duration'] == 213 and info['is_live'] is False, 'parses duration and live flag')
ok(info['webpage_url'].endswith('dQw4w9WgXcQ'), 'keeps the watch URL')

no_url = dict(sample); no_url.pop('url')
try:
    parse_info(json.dumps(no_url))
    ok(False, 'missing url raises')
except YouTubeError:
    ok(True, 'missing url raises a YouTubeError')

try:
    parse_info('not json at all')
    ok(False, 'garbage input raises')
except YouTubeError:
    ok(True, 'garbage input raises a YouTubeError')

try:
    parse_info('')
    ok(False, 'empty payload raises')
except YouTubeError:
    ok(True, 'empty payload raises a YouTubeError')

# last-line recovery: yt-dlp can emit progress noise before the JSON object
two_objects = 'noise line\n' + json.dumps(sample)
ok(parse_info(two_objects)['title'].startswith('Rick Astley'),
   'recovers the JSON object from noisy output')

# requested_downloads fallback (merged formats keep the URL there)
merged = dict(no_url)
merged['requested_downloads'] = [{"url": "https://rr9---sn-y.googlevideo.com/a"}]
ok(parse_info(json.dumps(merged))['url'].startswith('https://rr9'),
   'falls back to requested_downloads[0].url')

# live streams have no duration
live = dict(sample); live['is_live'] = True; live['duration'] = None
li = parse_info(json.dumps(live))
ok(li['is_live'] is True and format_duration(li['duration']) == '',
   'live streams report live and no duration')

# ---------------------------------------------------------------- command wiring
cmd = getattr(YouTube, 'yt', None)
ok(cmd is not None and cmd.name == 'yt', '/yt is registered as a hybrid command')
ok('youtube' in getattr(cmd, 'aliases', []), '/youtube is an alias')

print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
if FAIL:
    print("FAILED:", FAIL)
sys.exit(1 if FAIL else 0)
