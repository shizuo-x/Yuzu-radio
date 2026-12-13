"""Tests for the Yuzu design system (core/ui.py) and card renderer (core/cards.py).

Hermetic: no gateway, no network, no PocketBase. Pillow is exercised for real
(the image is in requirements.txt), and the fallback path is tested by flipping
the module's availability flag.

Run:  python tests/test_ui.py    (exit 0 = all pass)
"""
import io
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import discord  # noqa: E402

import core.ui as ui  # noqa: E402
import core.cards as cards  # noqa: E402

PASS, FAIL = [], []


def ok(cond, label):
    (PASS if cond else FAIL).append(label)
    print(("PASS" if cond else "FAIL") + f"  {label}")


# ---------------------------------------------------------------- flags
ok(ui.flag("Malaysia") == "🇲🇾", "flag: Malaysia -> MY")
ok(ui.flag("The Republic Of Korea") == "🇰🇷", "flag: formal Korean name normalises")
ok(ui.flag("The United Kingdom Of Great Britain And Northern Ireland") == "🇬🇧",
   "flag: the long UNESCO UK label resolves")
ok(ui.flag("The United States Of America") == "🇺🇸", "flag: long US label resolves")
ok(ui.flag("Türkiye") == "🇹🇷", "flag: Türkiye (non-ASCII) resolves")
ok(ui.flag("Islamic Republic Of Iran") == "🇮🇷", "flag: Iran's formal name resolves")
ok(ui.flag("The Russian Federation") == "🇷🇺", "flag: Russian Federation resolves")
ok(ui.flag("International") == "🌐", "flag: International gets the globe")
ok(ui.flag("") == "🌐", "flag: empty country gets the globe")
ok(ui.flag("Atlantis") == "🌐", "flag: unknown country degrades to the globe")
ok(ui.country_code("malaysia") == "MY", "country_code is case-insensitive")
ok(ui.country_code("The Netherlands") == "NL", "country_code strips a leading 'the'")
ok(ui.country_code("Narnia") == "", "country_code returns '' when unknown")
ok(ui.country_badge("Japan") == "🇯🇵 Japan", "country_badge composes flag + name")
ok(ui.country_badge("") == "🌐 International", "country_badge defaults to International")

# ---------------------------------------------------------------- numbers
ok(ui.fmt_int(1234567) == "1,234,567", "fmt_int groups thousands")
ok(ui.fmt_int("nope") == "0", "fmt_int is defensive")
ok(ui.compact(999) == "999", "compact leaves small numbers alone")
ok(ui.compact(1234) == "1.2k", "compact abbreviates thousands")
ok(ui.compact(3_400_000) == "3.4M", "compact abbreviates millions")
ok(ui.duration(0) == "0s", "duration: zero")
ok(ui.duration(45) == "45s", "duration: seconds")
ok(ui.duration(125) == "2m 05s", "duration: minutes are zero-padded")
ok(ui.duration(3725) == "1h 02m", "duration: hours drop seconds")
ok(ui.duration(90000) == "1d 01h", "duration: days")
ok(ui.duration(-5) == "0s", "duration never goes negative")

# ---------------------------------------------------------------- bars + labels
ok(ui.bar(0, 10) == "▱" * 10, "bar: 0% is empty")
ok(ui.bar(100, 10) == "▰" * 10, "bar: 100% is full")
ok(ui.bar(50, 10) == "▰" * 5 + "▱" * 5, "bar: 50% fills half")
ok(len(ui.bar(37, 12)) == 12, "bar keeps its width")
ok(ui.bar(500, 8) == "▰" * 8, "bar clamps above 100")
ok(len(ui.bar("x", 6)) == 6, "bar survives garbage input")
ok(ui.pct_label(69.6) == "70%", "pct_label rounds")
ok(ui.pct_label(None) == "0%", "pct_label defaults to 0%")
ok(ui.health_bar(90, 100).startswith("▰" * 11), "health_bar reflects the alive ratio")
ok("90 alive" in ui.health_bar(90, 100) and "10 dead" in ui.health_bar(90, 100),
   "health_bar prints both counts")
ok("2/7" in ui.page_bar(1, 7), "page_bar prints a 1-based page")
ok(ui.page_bar(99, 7).endswith("`7/7`"), "page_bar clamps an out-of-range page")

# ---------------------------------------------------------------- text shaping
long_name = "X" * 300
ok(len(ui.truncate(long_name, 100)) == 100, "truncate honours the limit")
ok(ui.truncate("short", 100) == "short", "truncate leaves short text alone")
ok(ui.truncate(None, 10) == "", "truncate handles None")
ok(ui.chips(["Pop", "pop", "Chill", "Rock", "Jazz"], limit=3) == "Pop · Chill · Rock",
   "chips dedupes case-insensitively and limits")
ok(ui.chips([], limit=3) == "", "chips of nothing is empty")
ok(ui.canonical_tag("60's") == "60s", "canonical_tag folds apostrophe decades")
ok(ui.canonical_tag("70ER") == "70s", "canonical_tag folds the German '-er' decade")
ok(ui.canonical_tag("1980") == "1980s", "canonical_tag expands a bare year")
ok(ui.chips(["60's", "60s", "70er", "70s"], limit=4) == "60's · 70er",
   "chips collapses cross-language decade duplicates")
ok(ui.normalised_tags(["Pop", "pop", "Chill"]) == ["Pop", "Chill"],
   "normalised_tags keeps first spelling and dedupes")
ok(ui.escape_block("# loud").startswith("\\#"), "escape_block neutralises a leading heading")
ok(ui.escape_md("# loud") == "# loud", "escape_md leaves a mid-line '#' readable")
ok(ui.clean_text("  A\t B  ") == "A B", "clean_text collapses tabs and padding")
ok(ui.clean_text("87.8\tMix FM") == "87.8 Mix FM", "clean_text fixes tab-separated station names")
ok(ui.escape_md("under_score*s") == "under\\_score\\*s", "escape_md escapes inline markers")
ok(ui.page_bar(0, 27).startswith("▰"), "page_bar fills on page one")
ok("🇲🇾" in ui.station_meta({"country": "Malaysia", "tags": ["Pop"]}),
   "station_meta leads with the flag")
ok(ui.station_meta({}) == "", "station_meta of empty data is empty")
label = ui.station_option_label("A very long station name " * 8, {"country": "Malaysia"})
ok(len(label) <= 100, "station option label fits Discord's 100-char cap")
ok(ui.station_option_label("Hitz", {"country": "Malaysia"}).startswith("🇲🇾"),
   "station option label carries the flag")

# ---------------------------------------------------------------- embeds
embed = ui.base_embed(title="T", description="D", colour_name="live")
ok(embed.colour == discord.Color(ui.LIVE), "base_embed uses the named palette colour")
ok(embed.footer.text == ui.FOOTER, "base_embed applies the brand footer")
ok(embed.timestamp is not None, "base_embed timestamps by default")
ok(ui.base_embed(title="T", timestamp=False).timestamp is None, "timestamp can be disabled")
ok(ui.base_embed(title="T", thumbnail="javascript:alert(1)").thumbnail.url is None,
   "base_embed refuses non-http thumbnails")
long_embed = ui.base_embed(title="T")
ui.add_field(long_embed, "N" * 400, "V" * 2000)
field = long_embed.fields[0]
ok(len(field.name) <= 256 and len(field.value) <= 1024, "add_field enforces Discord caps")
for i in range(40):
    ui.add_field(long_embed, f"f{i}", "v")
ok(len(long_embed.fields) == 25, "add_field stops at Discord's 25-field cap")
ok(ui.base_embed(description="x" * 9000).description is not None and
   len(ui.base_embed(description="x" * 9000).description) <= 4096,
   "base_embed clamps descriptions to 4096")
notice = ui.notice("Done", "body", kind="live")
ok(notice.title.startswith("✅"), "notice prefixes an icon per kind")
ok(notice.colour == discord.Color(ui.LIVE), "notice colours by kind")
err = ui.error_embed("Broke", "detail", hint="try again")
ok(err.colour == discord.Color(ui.DANGER), "error_embed is danger red")
ok("try again" in err.description, "error_embed appends the hint")
ok(ui.latency_grade(40)[1] == "live", "latency_grade: fast is live/green")
ok(ui.latency_grade(900)[1] == "danger", "latency_grade: terrible is danger")
ok(ui.full_bar_label("playing")[1] == "live", "full_bar_label maps playing -> live")
ok(ui.full_bar_label("nonsense")[1] == "idle", "full_bar_label defaults to idle")
rows = ui.ranked_rows([("A",), ("B",), ("C",), ("D",)])
ok("🥇" in rows and "🥈" in rows and "🥉" in rows and "`04`" in rows,
   "ranked_rows medals the podium and numbers the rest")

# ---------------------------------------------------------------- card renderer
png = cards.card_png("Hitz FM", country="Malaysia", tags=["Pop"], volume_pct=70,
                     uptime="1h 07m", score=3)
ok(png is not None, "card_png returns bytes")
ok(png[:8] == b"\x89PNG\r\n\x1a\n", "card_png emits a real PNG")
ok(len(png) > 5000, "card PNG has substance")
ok(cards.card_png("Hitz FM", country="Malaysia", tags=["Pop"], volume_pct=70,
                  uptime="1h 07m", score=3) == png, "card rendering is deterministic")
ok(cards.card_png("X" * 400) is not None, "absurdly long names still render")
ok(cards.card_png("Bad", volume_pct=999) is not None, "out-of-range volume still renders")

try:
    from PIL import Image
    im = Image.open(io.BytesIO(png))
    ok(im.size == (cards.WIDTH, cards.HEIGHT), "card is 960x280")
except Exception as exc:  # PIL missing is a fail for the image, not for the bot
    ok(False, f"card dimensions readable ({exc})")

f = cards.card_file("Hitz FM")
ok(f is not None and f.filename == "now_playing.png", "card_file wraps a named discord.File")

_saved = cards._PIL_OK
cards._PIL_OK = False
ok(cards.card_png("Hitz FM") is None, "card_png returns None when Pillow is missing")
ok(cards.card_file("Hitz FM") is None, "card_file returns None when Pillow is missing")
cards._PIL_OK = _saved

print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
if FAIL:
    for label in FAIL:
        print("  FAILED:", label)
    sys.exit(1)
sys.exit(0)
