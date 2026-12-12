"""Independent tests for the /yt mp3 cache and playlist probing.

No network, no Discord: yt-dlp/ffmpeg calls are stubbed or served from a temp dir.
Run:  python tests/test_ytcache.py    (exit 0 = all pass)
"""
import json
import os
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from core import ytcache  # noqa: E402
from core import youtube as Y  # noqa: E402
from cogs.playback import build_local_audio_source  # noqa: E402

PASS, FAIL = [], []


def ok(cond, label):
    (PASS if cond else FAIL).append(label)
    print(("PASS" if cond else "FAIL") + f"  {label}")


tmp = tempfile.mkdtemp(prefix='ytcache_test_')
ytcache.CACHE_DIR = tmp


def make_file(video_id, size=1024, age_seconds=0):
    p = ytcache.path_for(video_id)
    with open(p, 'wb') as f:
        f.write(b'\0' * size)
    if age_seconds:
        ts = time.time() - age_seconds
        os.utime(p, (ts, ts))
    return p


# ---------------------------------------------------------------- id safety
ok(ytcache.safe_id('dQw4w9WgXcQ') == 'dQw4w9WgXcQ', 'accepts normal video ids')
ok('/' not in ytcache.safe_id('../../etc/passwd'), 'strips path traversal slashes')
ok('..' not in ytcache.safe_id('../../etc/passwd'), 'strips traversal dots')
ok(ytcache.safe_id('') == 'unknown', 'empty id becomes "unknown"')
ok(ytcache.path_for('abc').startswith(tmp), 'path_for stays inside the cache dir')
ok(ytcache.path_for('x').endswith('.mp3'), 'cache files are .mp3')

# ---------------------------------------------------------------- cache state
ok(ytcache.is_cached('vid1') is False, 'unknown video is not cached')
p1 = make_file('vid1', size=1000)
ok(ytcache.is_cached('vid1') is True, 'written file counts as cached')
ok(ytcache.total_bytes() == 1000, 'total_bytes sums file sizes')
st = ytcache.stats()
ok(st['count'] == 1 and st['bytes'] == 1000 and st['dir'] == tmp, 'stats reports count/bytes/dir')

# a zero-byte file must not count as cached (interrupted download)
open(ytcache.path_for('vid0'), 'wb').close()
ok(ytcache.is_cached('vid0') is False, 'zero-byte file is not a cache hit')

# ---------------------------------------------------------------- LRU eviction
for i in range(2, 6):
    make_file(f'vid{i}', size=1000, age_seconds=(6 - i) * 100)  # vid2 oldest

ytcache.MAX_BYTES = 3000
deleted = ytcache.enforce()
remaining = {os.path.basename(p) for p in os.listdir(tmp) if p.endswith('.mp3')}
ok(len(deleted) >= 2, 'enforce evicts when over the byte cap')
ok(ytcache.total_bytes() <= 3000, 'cache is under the cap after enforce')
ok('vid2.mp3' not in remaining, 'the oldest file is evicted first')
ok('vid5.mp3' in remaining, 'the newest file survives')

# protect wins over recency
make_file('pinned', size=1000, age_seconds=99999)
ytcache.MAX_BYTES = 1500
ytcache.enforce(protect=['pinned'])
ok(ytcache.is_cached('pinned'), 'protected id is never evicted')

# age-based expiry
ytcache.MAX_BYTES = 10 * 1024 ** 2
make_file('ancient', size=10, age_seconds=40 * 86400)
ytcache.MAX_AGE_DAYS = 30
ytcache.enforce(protect=['pinned'])
ok(not ytcache.is_cached('ancient'), 'files older than MAX_AGE_DAYS are removed')

# ---------------------------------------------------------------- partials
open(os.path.join(tmp, 'vid9.webm'), 'wb').close()
open(os.path.join(tmp, 'vid9.mp3.part'), 'wb').close()
ytcache._cleanup_partials('vid9')
leftovers = [n for n in os.listdir(tmp) if n.startswith('vid9.')]
ok(leftovers == [], 'failed download leftovers are cleaned')

# ---------------------------------------------------------------- cache hit skips yt-dlp
make_file('hitme', size=2048)

called = {'n': 0}


def boom(*a, **k):
    called['n'] += 1
    raise AssertionError('yt-dlp must not run on a cache hit')


real_popen = ytcache.subprocess.Popen if hasattr(ytcache, 'subprocess') else None
import subprocess as _sp  # noqa: E402
orig_popen = _sp.Popen
_sp.Popen = boom
try:
    path = ytcache.download_mp3('hitme', 'https://www.youtube.com/watch?v=hitme')
    ok(path == ytcache.path_for('hitme'), 'download_mp3 returns the cached path')
    ok(called['n'] == 0, 'a cache hit never invokes yt-dlp')
finally:
    _sp.Popen = orig_popen

# ---------------------------------------------------------------- playlist probing
class FakeProc:
    def __init__(self, payload, returncode=0, stderr=''):
        self.stdout = payload
        self.stderr = stderr
        self.returncode = returncode


playlist = {
    "_type": "playlist",
    "title": "My Mix",
    "entries": [
        {"id": "aaa", "title": "First Song", "duration": 100},
        {"id": "bbb", "title": "Second Song", "duration": 200},
        {"id": "", "title": "broken entry"},
    ],
}
orig_run = Y.subprocess.run
Y.subprocess.run = lambda *a, **k: FakeProc(json.dumps(playlist))
try:
    info = Y.probe_target('https://www.youtube.com/playlist?list=X')
    ok(info['kind'] == 'playlist', 'playlist links are detected')
    ok(info['title'] == 'My Mix', 'playlist title is kept')
    ok(len(info['entries']) == 2, 'entries without an id are dropped')
    ok(info['entries'][0]['url'].endswith('v=aaa'), 'entry URLs are built from the id')

    single = {"_type": "video", "id": "ccc", "title": "Solo", "duration": 42}
    Y.subprocess.run = lambda *a, **k: FakeProc(json.dumps(single))
    info1 = Y.probe_target('https://youtu.be/ccc')
    ok(info1['kind'] == 'video' and info1['entries'][0]['id'] == 'ccc',
       'single videos are not treated as playlists')

    Y.subprocess.run = lambda *a, **k: FakeProc('', returncode=1, stderr='ERROR: Private video')
    try:
        Y.probe_target('https://youtu.be/x')
        ok(False, 'a failing probe raises')
    except Y.YouTubeError as e:
        ok('private' in str(e).lower(), 'probe errors are human readable')
finally:
    Y.subprocess.run = orig_run

# ---------------------------------------------------------------- loop flag
cap = {}


class FakeFF:
    def __init__(self, source, **kw):
        cap['kw'] = kw


build_local_audio_source('/x.mp3', ffmpeg_factory=FakeFF, loop=False)
ok('-stream_loop' not in (cap['kw'].get('before_options') or ''),
   '/yt tracks do not loop')
build_local_audio_source('/x.mp3', ffmpeg_factory=FakeFF, loop=True)
ok('-stream_loop' in (cap['kw'].get('before_options') or ''),
   '/padoru still loops')

print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
if FAIL:
    print("FAILED:", FAIL)
sys.exit(1 if FAIL else 0)
