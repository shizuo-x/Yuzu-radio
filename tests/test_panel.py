"""Tests for the persistent /setup control panel (cogs/panel.py).

Network-free and gateway-free: the embed helpers, station picker and panel
store are pure functions, and the View is only inspected for its shape.
Run:  python tests/test_panel.py    (exit 0 = all pass)
"""
import json
import os
import random
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import discord  # noqa: E402

import cogs.panel as PANEL  # noqa: E402
from cogs.controls import MAX_VOLUME  # noqa: E402

PASS, FAIL = [], []


def ok(cond, label):
    (PASS if cond else FAIL).append(label)
    print(("PASS" if cond else "FAIL") + f"  {label}")


# ---------------------------------------------------------------- volume math
ok(PANEL.VOLUME_STEP == 10, 'volume button step is 10%')
ok(PANEL.clamp_volume(150) == 150, 'clamp keeps in-range volume')
ok(PANEL.clamp_volume(999) == MAX_VOLUME, f'clamp caps at MAX_VOLUME ({MAX_VOLUME})')
ok(PANEL.clamp_volume(-40) == 0, 'clamp floors at 0')
ok(PANEL.clamp_volume('nonsense') == 100, 'unparseable volume falls back to 100%')
ok(PANEL.step_volume(95) == 105, 'step up from 95 is 105')
ok(PANEL.step_volume(195) == MAX_VOLUME, 'step up near the cap stops at the cap')
ok(PANEL.step_volume(5, -PANEL.VOLUME_STEP) == 0, 'step down near zero stops at 0')

# ---------------------------------------------------------------- status text
st_play = PANEL.playback_status({'stream_name': 'Jazz FM'}, connected=True, playing=True, paused=False)
ok('Jazz FM' in st_play and 'Playing' in st_play, 'playing status names the station')
st_pause = PANEL.playback_status({'stream_name': 'Jazz FM'}, connected=True, playing=False, paused=True)
ok('Paused' in st_pause and 'Jazz FM' in st_pause, 'paused status is distinct from playing')
st_conn = PANEL.playback_status({}, connected=True, playing=False, paused=False)
ok('Connected' in st_conn, 'connected-but-idle status says so')
st_idle = PANEL.playback_status(None, connected=False, playing=False, paused=False)
ok('Idle' in st_idle, 'disconnected status is idle')
ok(PANEL.playback_status(None, connected=False, playing=False, paused=False) == st_idle,
   'status is deterministic for the same inputs')

# ---------------------------------------------------------------- embed shape
playing_embed = PANEL.build_panel_embed('Yuzu', {'stream_name': 'Jazz FM', 'volume': 0.45},
                                        connected=True, playing=True, paused=False)
values = {f.name: f.value for f in playing_embed.fields}
ok('Station Control' in (playing_embed.title or ''), 'panel embed has a title')
ok(values.get('Volume') == '🔊 **45%**', 'embed renders volume from state fraction')
ok(playing_embed.colour == discord.Color.green(), 'playing panel is green')
paused_embed = PANEL.build_panel_embed('Yuzu', {'stream_name': 'Jazz FM'},
                                       connected=True, playing=False, paused=True)
ok(paused_embed.colour == discord.Color.orange(), 'paused panel is orange')
idle_embed = PANEL.build_panel_embed('Yuzu', {}, connected=False, playing=False, paused=False)
ok(idle_embed.colour == discord.Color.dark_grey(), 'idle panel is grey')
ok(idle_embed.footer.text == 'Anyone can use these buttons · Yuzu',
   'footer tells members the panel is shared')
ok(PANEL.build_panel_embed('Yuzu', {'volume': 2.5}, connected=False,
                           playing=False, paused=False).fields[0].value.endswith('200%**'),
   'out-of-range stored volume is clamped in the embed')

# ---------------------------------------------------------------- station picker
rng = random.Random(7)
catalog = [
    ('A FM', {'url': 'http://a'}),
    ('B FM', {'url': 'http://b'}),
    ('C FM', {'url': 'http://c'}),
    ('Broken FM', {}),
]
picked = PANEL.pick_next_station(catalog, current='A FM', rng=rng)
ok(picked is not None, 'picker returns a station')
ok(picked[0] in ('B FM', 'C FM'), 'picker never repeats the current station')
ok(all(p[0] != 'Broken FM' for p in
       (PANEL.pick_next_station(catalog, rng=random.Random(i)) for i in range(30))),
   'entries without a url are never chosen')
ok(PANEL.pick_next_station([], rng=rng) is None, 'empty catalog returns None')
ok(PANEL.pick_next_station([('Only', {'url': 'http://x'})], current='Only', rng=rng)[0] == 'Only',
   'a single-station catalog may repeat the current station')
dead_all = PANEL.pick_next_station(catalog, current='A FM', is_dead=lambda n: True, rng=rng)
ok(dead_all is not None, 'if every candidate is dead the panel still plays something')
alive = PANEL.pick_next_station(catalog, current='A FM', is_dead=lambda n: n == 'B FM',
                               rng=random.Random(3))
ok(alive[0] == 'C FM', 'dead stations are skipped when a live one exists')

# ---------------------------------------------------------------- view shape
ids = list(PANEL.CUSTOM_IDS.values())
ok(len(ids) == len(set(ids)) == 7, 'seven unique custom_ids')
ok(all(i.startswith('yuzu:panel:') for i in ids), 'custom_ids are namespaced')
ok(all(len(i) <= 100 for i in ids), 'custom_ids fit Discord\'s 100-char limit')

fake_cog = type('FakeCog', (), {})()
view = PANEL.ControlPanelView(fake_cog)
ok(view.timeout is None, 'view is persistent (timeout=None)')
ok(len(view.children) == 7, 'view has all seven buttons')
ok([c.custom_id for c in view.children] == [PANEL.CUSTOM_IDS[k] for k in
                                            ('play_pause', 'stop', 'next', 'vol_down',
                                             'vol_up', 'now', 'remove')],
   'button custom_ids match the registered constants')
ok(max(c.row for c in view.children) <= 4 and
   all(0 <= c.row <= 4 for c in view.children), 'every row fits 0-4')
ok(all(c.label is None or len(c.label) <= 80 for c in view.children),
   'button labels fit Discord\'s 80-char limit')

# ---------------------------------------------------------------- panel store
tmpdir = tempfile.mkdtemp(prefix='yuzu_panel_')
path = os.path.join(tmpdir, 'panels.json')
store = {'111': {'channel_id': 222, 'message_id': 333}}
PANEL.save_panels(store, path)
ok(os.path.exists(path), 'save_panels writes the file')
ok(PANEL.load_panels(path) == store, 'panels round-trip through disk')
ok(PANEL.load_panels(os.path.join(tmpdir, 'missing.json')) == {}, 'missing file -> empty map')

bad = os.path.join(tmpdir, 'bad.json')
with open(bad, 'w', encoding='utf-8') as fh:
    fh.write('{not json')
ok(PANEL.load_panels(bad) == {}, 'corrupt panels.json does not crash the cog')

mixed = os.path.join(tmpdir, 'mixed.json')
with open(mixed, 'w', encoding='utf-8') as fh:
    json.dump({'111': {'channel_id': 2, 'message_id': 3},
               '222': {'channel_id': 'x'},
               '333': 'nope'}, fh)
ok(PANEL.load_panels(mixed) == {'111': {'channel_id': 2, 'message_id': 3}},
   'malformed panel records are dropped, good ones kept')

print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
if FAIL:
    for label in FAIL:
        print("  FAILED:", label)
    sys.exit(1)
sys.exit(0)
