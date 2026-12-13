# ./core/cards.py
"""Server-side rendered PNG cards (Pillow) — the "Dank Memer" layer.

Discord embeds can only do text; the bots people remember render an image. This
module draws a wide now-playing card (gradient, station name, country/tags, live
waveform, volume + uptime) and hands back a `discord.File`.

Stability contract:
- Pillow and the DejaVu fonts are guaranteed by the image (`requirements.txt` +
  python:3.11-slim), but *nothing* here may ever break playback. Every public
  function returns None on any failure and the caller falls back to a text-only
  embed. Callers must not assume a card exists.
- Rendering is pure CPU and deterministic (the waveform is seeded by the station
  name), so tests can assert bytes without a browser or a gateway.
"""

from __future__ import annotations

import hashlib
import io
import logging
import math
import random
from typing import Iterable, Optional, Sequence

from core import ui

logger = logging.getLogger('discord_bot.core.cards')

try:  # Pillow is in requirements.txt, but the bot must boot even if it is absent.
    from PIL import Image, ImageDraw, ImageFont
    _PIL_OK = True
except Exception as exc:  # pragma: no cover - exercised only on a broken image
    Image = ImageDraw = ImageFont = None  # type: ignore[assignment]
    _PIL_OK = False
    logger.warning(f"Pillow unavailable ({exc}); cards will fall back to embeds.")

# --- design tokens shared with core/ui.py (kept numeric here: PIL wants tuples) ---
WIDTH, HEIGHT = 960, 280
BG_TOP = (28, 22, 33)
BG_BOTTOM = (17, 13, 21)
BRAND = (255, 182, 39)
BRAND_SOFT = (255, 205, 110)
TEXT = (247, 243, 250)
MUTED = (176, 163, 190)
GREEN = (53, 208, 127)
AMBER = (245, 165, 36)
DIVIDER = (58, 47, 68)

_FONT_CANDIDATES = {
    'bold': ('/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf',
             'C:/Windows/Fonts/segoeuib.ttf', 'C:/Windows/Fonts/arialbd.ttf'),
    'regular': ('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',
                'C:/Windows/Fonts/segoeui.ttf', 'C:/Windows/Fonts/arial.ttf'),
    'mono': ('/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf',
             'C:/Windows/Fonts/consola.ttf', 'C:/Windows/Fonts/cour.ttf'),
}
_font_cache: dict = {}


def _font(size: int, weight: str = 'regular'):
    key = (size, weight)
    if key in _font_cache:
        return _font_cache[key]
    if not _PIL_OK:
        return None
    for path in _FONT_CANDIDATES.get(weight, ()):
        try:
            font = ImageFont.truetype(path, size)
            _font_cache[key] = font
            return font
        except (OSError, ValueError):
            continue
    try:  # Pillow >= 10.1 ships a scalable built-in
        font = ImageFont.load_default(size=size)
    except TypeError:  # very old Pillow
        font = ImageFont.load_default()
    _font_cache[key] = font
    return font


def _fit(draw, text: str, font, max_width: int) -> str:
    """Ellipsises `text` so it fits `max_width` at `font`."""
    if not text:
        return ''
    if draw.textlength(text, font=font) <= max_width:
        return text
    ellipsis = '…'
    low, high = 0, len(text)
    while low < high:
        mid = (low + high + 1) // 2
        if draw.textlength(text[:mid] + ellipsis, font=font) <= max_width:
            low = mid
        else:
            high = mid - 1
    return text[:low].rstrip() + ellipsis


def _gradient(width: int, height: int):
    img = Image.new('RGB', (width, height), BG_TOP)
    top = Image.new('RGB', (1, height))
    for y in range(height):
        t = y / max(1, height - 1)
        top.putpixel((0, y), (
            int(BG_TOP[0] + (BG_BOTTOM[0] - BG_TOP[0]) * t),
            int(BG_TOP[1] + (BG_BOTTOM[1] - BG_TOP[1]) * t),
            int(BG_TOP[2] + (BG_BOTTOM[2] - BG_TOP[2]) * t),
        ))
    return img.paste(top.resize((width, height)))


def _wave(img, seed: str, bars: int = 74, x0: int = 36, center: int = 212,
          max_h: int = 22, bar_w: int = 4, gap: int = 4):
    """Deterministic mirrored waveform: same station, same shape, every render."""
    rng = random.Random(int(hashlib.sha256((seed or 'yuzu').encode()).hexdigest()[:8], 16))
    draw = ImageDraw.Draw(img, 'RGBA')
    for i in range(bars):
        envelope = math.sin(math.pi * (i / max(1, bars - 1))) ** 0.55
        height = max(2, int((3 + rng.random() * max_h) * (0.35 + 0.65 * envelope)))
        x = x0 + i * (bar_w + gap)
        # Brand fades toward the right edge so the image breathes.
        alpha = int(230 - 110 * (i / max(1, bars - 1)))
        colour = (BRAND[0], BRAND[1], BRAND[2], max(45, alpha))
        draw.rounded_rectangle([x, center - height, x + bar_w, center + height],
                               radius=2, fill=colour)


def _pill(draw, xy, text: str, font, fill, text_fill=(20, 16, 24)):
    x, y, w, h = xy
    draw.rounded_rectangle([x, y, x + w, y + h], radius=h // 2, fill=fill)
    tw = draw.textlength(text, font=font)
    draw.text((x + (w - tw) / 2, y + (h - font.size) / 2 - 1), text, font=font, fill=text_fill)


def card_png(station_name: str, *, country: str = '', tags: Optional[Sequence[str]] = None,
             volume_pct: int = 100, uptime: str = 'live', state: str = 'playing',
             score: Optional[int] = None, requested_by: str = '') -> Optional[bytes]:
    """Renders the now-playing card to PNG bytes, or None if Pillow failed."""
    if not _PIL_OK:
        return None
    try:
        img = Image.new('RGB', (WIDTH, HEIGHT))
        _gradient(WIDTH, HEIGHT)
        img = img.convert('RGBA')

        # Soft brand glow, top-right corner.
        glow = Image.new('RGBA', (WIDTH, HEIGHT), (0, 0, 0, 0))
        gd = ImageDraw.Draw(glow)
        gd.ellipse([WIDTH - 320, -230, WIDTH + 80, 40], fill=(BRAND[0], BRAND[1], BRAND[2], 24))
        gd.ellipse([WIDTH - 210, -170, WIDTH + 10, -10], fill=(BRAND[0], BRAND[1], BRAND[2], 14))
        img = Image.alpha_composite(img, glow)

        draw = ImageDraw.Draw(img, 'RGBA')
        draw.rectangle([0, 0, 8, HEIGHT], fill=BRAND + (255,))
        draw.line([(36, 250), (WIDTH - 36, 250)], fill=DIVIDER + (255,), width=1)

        _wave(img, station_name)

        f_word = _font(15, 'bold')
        f_eyebrow = _font(15, 'bold')
        f_title = _font(42, 'bold')
        f_meta = _font(19, 'regular')
        f_small = _font(16, 'regular')
        f_tiny = _font(14, 'regular')
        f_pill = _font(15, 'bold')

        # Wordmark with manual letter spacing (PIL has no tracking).
        x = 36
        for ch in 'YUZU RADIO':
            draw.text((x, 26), ch, font=f_word, fill=MUTED)
            x += draw.textlength(ch, font=f_word) + 1.6

        live = state == 'playing'
        label = '● LIVE' if live else ('II PAUSED' if state == 'paused' else 'IDLE')
        pill_colour = GREEN if live else (AMBER if state == 'paused' else (120, 110, 130))
        _pill(draw, (WIDTH - 156, 24, 118, 30), label, f_pill, pill_colour)

        draw.text((36, 56), 'NOW PLAYING', font=f_eyebrow, fill=BRAND_SOFT)

        # Title: up to two lines, then ellipsis.
        title_font = f_title
        max_title_w = WIDTH - 330
        title = ' '.join((station_name or 'Unknown station').split())
        if draw.textlength(title, font=title_font) > max_title_w:
            title_font = _font(36, 'bold')  # two-line titles step down a size
            words, line1, rest = title.split(' '), '', []
            for word in words:
                candidate = (line1 + ' ' + word).strip()
                if draw.textlength(candidate, font=title_font) <= max_title_w and not rest:
                    line1 = candidate
                else:
                    rest.append(word)
            if not line1:
                line1, rest = _fit(draw, title, title_font, max_title_w), []
            draw.text((36, 80), line1, font=title_font, fill=TEXT)
            if rest:
                draw.text((36, 118), _fit(draw, ' '.join(rest), title_font, max_title_w),
                          font=title_font, fill=TEXT)
            meta_y = 164
        else:
            draw.text((36, 88), _fit(draw, title, title_font, max_title_w), font=title_font, fill=TEXT)
            meta_y = 146

        meta_bits = []
        if country:
            meta_bits.append(country)
        meta_bits.extend(ui.normalised_tags(tags or [], limit=3))
        meta = '  ·  '.join(meta_bits) or 'Streaming radio'
        draw.text((38, meta_y), _fit(draw, meta, f_meta, WIDTH - 380), font=f_meta, fill=MUTED)

        # Right column: uptime + volume.
        rx = WIDTH - 36
        col_x = rx - 200
        draw.text((col_x, 96), 'UPTIME', font=f_tiny, fill=MUTED)
        up_text = _fit(draw, uptime or 'live', f_tiny, 90)
        draw.text((rx - draw.textlength(up_text, font=f_tiny), 96), up_text, font=f_tiny, fill=TEXT)

        draw.text((col_x, 150), 'VOLUME', font=f_tiny, fill=MUTED)
        vol_text = f'{volume_pct}%'
        draw.text((rx - draw.textlength(vol_text, font=f_tiny), 150), vol_text, font=f_tiny, fill=TEXT)
        track_x0, track_x1, track_y = rx - 210, rx, 172
        draw.rounded_rectangle([track_x0, track_y, track_x1, track_y + 8], radius=4,
                               fill=(58, 47, 68, 255))
        clamped = max(0, min(100, int(volume_pct)))
        fill_w = int(round((track_x1 - track_x0) * clamped / 100.0))
        if fill_w > 0:
            draw.rounded_rectangle([track_x0, track_y, track_x0 + fill_w, track_y + 8],
                                   radius=4, fill=BRAND + (255,))
            draw.ellipse([track_x0 + fill_w - 5, track_y - 2, track_x0 + fill_w + 5, track_y + 10],
                         fill=(255, 250, 240, 255))

        if score:
            tone = GREEN if score >= 0 else (255, 120, 120)
            draw.text((col_x, 200), 'SCORE', font=f_tiny, fill=MUTED)
            text = f'{score:+d}'
            draw.text((rx - draw.textlength(text, font=f_tiny), 200), text,
                      font=f_tiny, fill=tone)

        if requested_by:
            text = _fit(draw, f'requested by {requested_by}', f_tiny, 320)
            draw.text((36, 260), text, font=f_tiny, fill=MUTED)

        draw.text((rx - draw.textlength('yuzu · radio', font=f_tiny), 260),
                  'yuzu · radio', font=f_tiny, fill=MUTED)

        out = io.BytesIO()
        img.convert('RGB').save(out, format='PNG', optimize=True)
        return out.getvalue()
    except Exception as exc:  # never let art break audio
        logger.warning(f"Card render failed ({exc}); falling back to text embed.")
        return None


def card_file(station_name: str, **kwargs):
    """`discord.File` for the now-playing card, or None."""
    data = card_png(station_name, **kwargs)
    if not data:
        return None
    try:
        import discord
        return discord.File(io.BytesIO(data), filename='now_playing.png')
    except Exception as exc:
        logger.warning(f"Card file build failed ({exc}).")
        return None
