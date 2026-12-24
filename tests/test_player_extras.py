"""Independent orchestrator tests for the Tier 1/2 player extras.

Covers: station health cache, sleep-duration parsing, failover ranking,
user preference memory, station votes, favourites storage, /padoru asset.

Network-free and Discord-free (no connection, no voice).
Run:  python tests/test_player_extras.py    (exit 0 = all pass)
"""
import os
import sys
import tempfile
from types import SimpleNamespace

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import config  # noqa: E402
from core.station_health import StationHealth, DEAD_AFTER_FAILS, health_key  # noqa: E402
from core.stations import StationManager  # noqa: E402
from core import prefs as P  # noqa: E402
from core import votes as V  # noqa: E402
from cogs.controls import parse_duration, format_duration, MAX_VOLUME  # noqa: E402
import cogs.favorites as F  # noqa: E402
import cogs.padoru as PAD  # noqa: E402

PASS, FAIL = [], []


def ok(cond, label):
    (PASS if cond else FAIL).append(label)
    print(("PASS" if cond else "FAIL") + f"  {label}")


tmpdir = tempfile.mkdtemp(prefix='yuzu_extras_')

# ---------------------------------------------------------------- station health
hf = os.path.join(tmpdir, 'health.json')
h = StationHealth(path=hf)
ok(h.is_dead('Europe 1') is False, 'unknown station is never dead')
for _ in range(DEAD_AFTER_FAILS - 1):
    h.mark_fail('Europe 1')
ok(h.is_dead('Europe 1') is False, 'one flaky failure does not blacklist')
h.mark_fail('Europe 1')
ok(h.is_dead('Europe 1') is True, f'{DEAD_AFTER_FAILS} consecutive failures mark dead')
ok(h.fail_count('Europe 1') == DEAD_AFTER_FAILS, 'failure count accumulates')
h.mark_ok('Europe 1')
ok(h.is_dead('Europe 1') is False, 'a single success clears the dead flag')
ok(h.fail_count('Europe 1') == 0, 'success resets the failure count')

h.mark_fail('Dead FM')
h.mark_fail('Dead FM')
h.save()
reloaded = StationHealth(path=hf)
ok(reloaded.is_dead('Dead FM') is True, 'health cache survives a reload')
ok(reloaded.stats()['dead'] == 1, 'stats counts dead stations')
ok('dead fm' in reloaded.dead_names(), 'dead_names uses normalised keys')
ok(health_key('  Spaced   Name ') == 'spaced name', 'health_key collapses whitespace')
ok(reloaded.stalest(['A', 'Dead FM', 'B'], 2) == ['A', 'B'],
   'stalest() probes never-checked stations before recently-checked ones')

# ---------------------------------------------------------------- duration parsing
ok(parse_duration('30m') == 1800, 'parses minutes')
ok(parse_duration('1h') == 3600, 'parses hours')
ok(parse_duration('90s') == 90, 'parses seconds')
ok(parse_duration('1h30m') == 5400, 'parses combined durations')
ok(parse_duration('45') == 2700, 'bare number means minutes')
ok(parse_duration('off') is None, 'cancel words are not durations')
ok(parse_duration('banana') is None, 'garbage is rejected')
ok(format_duration(5400) == '1h 30m', 'formats hours+minutes')
ok(format_duration(90) == '1m 30s', 'formats minutes+seconds')
ok(MAX_VOLUME >= 100, 'volume ceiling allows boosting')

# ---------------------------------------------------------------- failover ranking
sm = object.__new__(StationManager)
sm.stations = {
    'French One': {'country': 'France', 'tags': ['pop'], 'is_featured': False, 'url': 'u1'},
    'French Two': {'country': 'France', 'tags': ['jazz'], 'is_featured': True, 'url': 'u2'},
    'German One': {'country': 'Germany', 'tags': ['pop'], 'is_featured': False, 'url': 'u3'},
    'Broken French': {'country': 'France', 'tags': ['pop'], 'is_featured': True, 'url': 'u4'},
    'Loner': {'country': 'Peru', 'tags': [], 'is_featured': False, 'url': 'u5'},
}
alts = sm.failover_candidates(exclude='French One', country='France', tags=['jazz'], limit=5)
names = [n for n, _ in alts]
ok('French One' not in names, 'failover never returns the station that failed')
ok(names and names[0] == 'French Two', 'same country + shared tag ranks first')
ok('Loner' not in names, 'unrelated countries are not offered as fallbacks')

alts_dead = sm.failover_candidates(exclude='French One', country='France',
                                   tags=['pop'], limit=5, is_dead=lambda n: n == 'Broken French')
ok('Broken French' not in [n for n, _ in alts_dead], 'known-dead stations are skipped')
ok(sm.failover_candidates(exclude='X', country=None, tags=None, limit=5) == [],
   'no country and no tags yields no candidates')

# ---------------------------------------------------------------- preference memory
P.PREFS_FILE = os.path.join(tmpdir, 'prefs.json')
P.record_play(111, 'DZRH')
P.record_play(111, 'Jazz FM')
P.record_play(111, 'DZRH')
P.record_play(222, 'Other Station')
ok(P.recent_for(111)[0] == 'DZRH', 'most recent play is first')
ok(P.recent_for(111).count('DZRH') == 1, 'repeat plays are deduped in recents')
ok(P.favourite_for(111) == 'DZRH', 'most-played station is remembered')
ok('DZRH' in P.summary_for(111), 'taste summary mentions the favourite')
ok(P.summary_for(999) == '', 'unknown user has no taste summary')
ok(P.recent_for(222) == ['Other Station'], 'users do not share history')

# ---------------------------------------------------------------- votes
V.VOTES_FILE = os.path.join(tmpdir, 'votes.json')
V.record_vote('DZRH', 'up')
V.record_vote('DZRH', 'up')
V.record_vote('DZRH', 'down')
ok(V.score('DZRH') == 1, 'score = up minus down')
ok(V.score('dzrh') == 1, 'votes are keyed case-insensitively')
ok(V.totals()['up'] == 2 and V.totals()['down'] == 1, 'totals aggregate both directions')
ok(V.top(1) and V.top(1)[0][0] == 'DZRH', 'top() ranks by net score')

# ---------------------------------------------------------------- favourites
F.FAVS_DB = os.path.join(tmpdir, 'favs.db')
ok(F._add('u1', 'DZRH', 'id1') == 'added', 'favourite is stored')
ok(F._add('u1', 'DZRH', 'id1') == 'exists', 'duplicate favourite is rejected')
ok([r[0] for r in F._list('u1')] == ['DZRH'], 'favourite list returns the station')
ok(F._remove('u1', 'DZRH') is True, 'favourite is removed')
ok(F._remove('u1', 'DZRH') is False, 'removing a missing favourite returns False')
ok(F._list('u2') == [], 'favourites are per-user')
for i in range(F.MAX_FAVS):
    F._add('u3', f'Station {i}', f'id{i}')
ok(F._add('u3', 'One Too Many', 'x') == 'full', 'favourite cap is enforced')

# ---------------------------------------------------------------- padoru asset
ok(os.path.exists(PAD.PADORU_FILE) is True, '/padoru asset ships in assets/padoru.mp3')
ok(os.path.getsize(PAD.PADORU_FILE) > 1_000_000, 'padoru asset is the real 3-minute MP3')
ok(PAD.PADORU_TITLE.startswith('Padoru'), 'padoru display title is set')

# ---------------------------------------------------------------- owner constant
ok(config.BOT_OWNER_ID == 278205208797118464, 'owner id is hard-coded to the owner')
ok(hasattr(config, 'VOTE_UP_REACTION') and hasattr(config, 'VOTE_DOWN_REACTION'),
   'vote reactions are configured')

# ---------------------------------------------------------------- padoru ffmpeg argv
from cogs.playback import build_local_audio_source  # noqa: E402

cap = {}


class FakeFFmpeg:
    def __init__(self, source, **kwargs):
        cap['source'] = source
        cap['kw'] = kwargs


src = build_local_audio_source('/x/padoru.mp3', ffmpeg_factory=FakeFFmpeg)
ok(isinstance(src, FakeFFmpeg), 'build_local_audio_source uses the injectable factory')
ok(cap['source'] == '/x/padoru.mp3', 'the local file is the ffmpeg input')
ok('-stream_loop' in (cap['kw'].get('before_options') or ''),
   '-stream_loop goes in before_options (an INPUT option, before -i)')
ok('-stream_loop' not in (cap['kw'].get('options') or ''),
   '-stream_loop is NOT passed after -i (that made /padoru exit instantly with no audio)')

# ---------------------------------------------------------------- counted source
from cogs.playback import _CountedSource  # noqa: E402


class FakeSrc:
    def __init__(self, chunks):
        self.chunks = list(chunks)

    def read(self):
        return self.chunks.pop(0) if self.chunks else b''

    def is_opus(self):
        return False

    def cleanup(self):
        pass


cs = _CountedSource(FakeSrc([b'a' * 100, b'b' * 50, b'']))
cs.read(); cs.read(); cs.read()
ok(cs.bytes_read == 150, 'counted source sums the bytes the player pulls')
ok(cs.reads == 2, 'counted source counts only non-empty reads')
ok(cs.is_opus() is False, 'counted source forwards is_opus')

# ---------------------------------------------------------------- command registration
from cogs.playback import Playback  # noqa: E402
from cogs.controls import Controls  # noqa: E402
from cogs.favorites import Favorites  # noqa: E402
from cogs.padoru import Padoru  # noqa: E402
from cogs.diagnostics import Diagnostics  # noqa: E402
import cogs.utility as U  # noqa: E402

expected = [
    (Playback, 'play'), (Playback, 'stop'), (Playback, 'leave'), (Playback, 'now'),
    (Controls, 'volume'), (Controls, 'pause'), (Controls, 'resume'), (Controls, 'sleep'),
    (Favorites, 'fav'), (Favorites, 'unfav'), (Favorites, 'favs'),
    (Padoru, 'padoru'), (Diagnostics, 'stats'),
]
missing = [f"{cls.__name__}.{name}" for cls, name in expected
           if getattr(getattr(cls, name, None), 'name', None) != name]
ok(missing == [], f'all new commands register ({len(expected)} checked){"" if not missing else ": " + str(missing)}')

ok(hasattr(Playback, 'play_autocomplete'), '/play declares an autocomplete callback')
ok(hasattr(U.StationBrowserView, 'search_button'), '/list has a search button')
ok(hasattr(U, 'StationSearchModal'), '/list search modal exists')

# ---------------------------------------------------------------- station input resolution
# Regression: /list passes a display NAME to _play_command_logic; get_by_id() returns
# None for it, and unpacking that None raised TypeError -> "Something went wrong while
# trying to play that station" for every station in the browser.
class _FakeSM:
    def __init__(self, id_hit):
        self._id_hit = id_hit

    def get_by_id(self, key):
        return self._id_hit if key == 'rec123' else None

    def fuzzy_find_station(self, key):
        if key and key.casefold() == 'dzrh':
            return ('DZRH', {'name': 'DZRH', 'url': 'http://x', 'station_id': 'rec123'})
        return (None, None)


_pb2 = object.__new__(Playback)
_pb2.bot = SimpleNamespace(station_manager=_FakeSM(('DZRH', {'name': 'DZRH', 'station_id': 'rec123'})))
ok(_pb2._resolve_station_input('rec123')[0] == 'DZRH', 'station_id resolves by id')
ok(_pb2._resolve_station_input('dzrh')[0] == 'DZRH', 'a display name falls through to fuzzy')
ok(_pb2._resolve_station_input('no-such-station') == (None, None),
   'an unknown input returns (None, None) instead of raising')

_pb2.bot = SimpleNamespace(station_manager=_FakeSM(None))
ok(_pb2._resolve_station_input('dzrh')[0] == 'DZRH',
   'get_by_id returning None does NOT crash the name path (the /list bug)')
ok(_pb2._resolve_station_input('rec123') == (None, None),
   'an id miss with no fuzzy match degrades cleanly')

_fav = object.__new__(Favorites)
_fav.bot = SimpleNamespace(station_manager=_FakeSM(None))
ok(_fav._resolve('dzrh')[0] == 'DZRH', 'favourites resolver survives a non-id query')
_fav.bot = SimpleNamespace(station_manager=_FakeSM(('DZRH', {'name': 'DZRH', 'station_id': 'rec123'})))
ok(_fav._resolve('rec123')[0] == 'DZRH', 'favourites resolver uses an id hit')

print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
if FAIL:
    print("FAILED:", FAIL)
sys.exit(1 if FAIL else 0)
