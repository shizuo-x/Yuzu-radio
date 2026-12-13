# ./core/ui.py
"""Yuzu design system — palette, icons, flags, bars and embed primitives.

Every visual command should render through this module so the bot reads as one
product instead of a pile of default Discord embeds. Nothing here touches the
network, the gateway, or config: it is pure string/embed construction, which is
exactly why it is fully unit-testable (see tests/test_ui.py).

Rules of the house
------------------
- Discord hard limits are enforced here, not at call sites: field name/value
  lengths are truncated, descriptions are clamped, colours are named.
- Emoji are the icon set. They render on every platform, cost no assets, and
  survive a CDN outage — local SVGs cannot be shown in an embed.
- Numbers are humanised (1,234 / 1.2k / 3.4M) and never raw floats.
"""

from __future__ import annotations

import datetime as _dt
import math
import re
import unicodedata
from typing import Iterable, Optional, Sequence

import discord

# --------------------------------------------------------------------------- #
# Palette
# --------------------------------------------------------------------------- #

BRAND = 0xFFB627        # yuzu peel: the default accent everywhere
LIVE = 0x35D07F         # playing
PAUSED = 0xF5A524       # held mid-stream
IDLE = 0x6B7280         # connected, nothing playing
DANGER = 0xF04438       # failures
WARNING = 0xF79009      # degraded but working
INFO = 0x5AA9FF         # neutral facts, browse UI
AI = 0xB38CFF           # assistant surfaces
GOLD = 0xF5C542         # favourites, achievements
PINK = 0xFF7AB2         # confessions
PLUM = 0x2B2233         # deep background accents

BRAND_COLOR = discord.Color(BRAND)


def colour(name: str) -> discord.Color:
    """Named palette lookup with a brand fallback."""
    return discord.Color({
        'brand': BRAND, 'live': LIVE, 'paused': PAUSED, 'idle': IDLE,
        'danger': DANGER, 'warning': WARNING, 'info': INFO, 'ai': AI,
        'gold': GOLD, 'pink': PINK, 'plum': PLUM,
    }.get(name, BRAND))


# --------------------------------------------------------------------------- #
# Icons
# --------------------------------------------------------------------------- #

ICONS = {
    'play': '▶️', 'pause': '⏸️', 'stop': '⏹️', 'next': '⏭️',
    'radio': '📻', 'globe': '🌍', 'tag': '🏷️', 'headphones': '🎧',
    'volume': '🔊', 'mute': '🔇', 'mic': '🎙️', 'wave': '🌊',
    'clock': '⏱️', 'timer': '⏳', 'calendar': '📅', 'alarm': '⏰',
    'repeat': '🔁', 'star': '⭐', 'heart': '❤️', 'fire': '🔥',
    'sparkle': '✨', 'bolt': '⚡', 'signal': '📶', 'disc': '💿',
    'search': '🔎', 'list': '🗂️', 'shuffle': '🔀', 'close': '✖️',
    'check': '✅', 'cross': '❌', 'warn': '⚠️', 'info': 'ℹ️',
    'crown': '👑', 'trophy': '🏆', 'medal': '🥇', 'chart': '📊',
    'upload': '⬆️', 'download': '⬇️', 'link': '🔗', 'trash': '🗑️',
    'brain': '🧠', 'shield': '🛡️', 'gear': '⚙️', 'key': '🔑',
    'map': '🗺️', 'pin': '📍', 'gem': '💎', 'moon': '🌙',
    'sun': '☀️', 'snow': '❄️', 'gift': '🎁', 'letter': '💌',
    'health': '🩺', 'database': '🗄️', 'satellite': '📡', 'glow': '🌟',
    'up': '🔼', 'down': '🔽', 'dot': '·', 'dash': '—',
}


def icon(name: str, fallback: str = '•') -> str:
    return ICONS.get(name, fallback)


# --------------------------------------------------------------------------- #
# Flags
# --------------------------------------------------------------------------- #

# Normalised country label -> ISO 3166-1 alpha-2. The catalog stores UNESCO-style
# formal names ("The United Kingdom Of Great Britain And Northern Ireland"), so the
# map is keyed on a normalised form and includes the short names people actually type.
_ISO = {
    'malaysia': 'MY', 'indonesia': 'ID', 'vietnam': 'VN', 'viet nam': 'VN',
    'republic of korea': 'KR', 'korea': 'KR', 'south korea': 'KR',
    'thailand': 'TH', 'india': 'IN', 'france': 'FR', 'germany': 'DE',
    'united states of america': 'US', 'united states': 'US', 'usa': 'US', 'us': 'US',
    'united kingdom of great britain and northern ireland': 'GB',
    'united kingdom': 'GB', 'uk': 'GB', 'great britain': 'GB', 'england': 'GB',
    'italy': 'IT', 'turkiye': 'TR', 'turkey': 'TR', 'poland': 'PL', 'egypt': 'EG',
    'china': 'CN', 'spain': 'ES', 'nigeria': 'NG', 'austria': 'AT',
    'netherlands': 'NL', 'holland': 'NL', 'canada': 'CA',
    'islamic republic of iran': 'IR', 'iran': 'IR',
    'russian federation': 'RU', 'russia': 'RU', 'tunisia': 'TN',
    'philippines': 'PH', 'brazil': 'BR', 'hungary': 'HU', 'japan': 'JP',
    'mexico': 'MX', 'peru': 'PE', 'slovakia': 'SK', 'ukraine': 'UA',
    'honduras': 'HN', 'argentina': 'AR', 'australia': 'AU', 'belgium': 'BE',
    'bulgaria': 'BG', 'chile': 'CL', 'colombia': 'CO', 'croatia': 'HR',
    'czechia': 'CZ', 'czech republic': 'CZ', 'denmark': 'DK', 'ecuador': 'EC',
    'estonia': 'EE', 'finland': 'FI', 'greece': 'GR', 'hong kong': 'HK',
    'iceland': 'IS', 'ireland': 'IE', 'israel': 'IL', 'jamaica': 'JM',
    'kenya': 'KE', 'latvia': 'LV', 'lebanon': 'LB', 'lithuania': 'LT',
    'luxembourg': 'LU', 'morocco': 'MA', 'nepal': 'NP', 'new zealand': 'NZ',
    'norway': 'NO', 'pakistan': 'PK', 'panama': 'PA', 'paraguay': 'PY',
    'portugal': 'PT', 'qatar': 'QA', 'romania': 'RO', 'saudi arabia': 'SA',
    'serbia': 'RS', 'singapore': 'SG', 'slovenia': 'SI', 'south africa': 'ZA',
    'sweden': 'SE', 'switzerland': 'CH', 'taiwan': 'TW', 'uruguay': 'UY',
    'venezuela': 'VE', 'algeria': 'DZ', 'armenia': 'AM', 'bahrain': 'BH',
    'bangladesh': 'BD', 'belarus': 'BY', 'bolivia': 'BO', 'bosnia and herzegovina': 'BA',
    'costa rica': 'CR', 'cuba': 'CU', 'cyprus': 'CY', 'dominican republic': 'DO',
    'el salvador': 'SV', 'georgia': 'GE', 'ghana': 'GH', 'guatemala': 'GT',
    'iraq': 'IQ', 'jordan': 'JO', 'kazakhstan': 'KZ', 'kuwait': 'KW',
    'moldova': 'MD', 'mongolia': 'MN', 'montenegro': 'ME', 'north macedonia': 'MK',
    'oman': 'OM', 'sri lanka': 'LK', 'syria': 'SY', 'tanzania': 'TZ',
    'united arab emirates': 'AE', 'uae': 'AE', 'uzbekistan': 'UZ',
    'international': '', 'unknown': '', 'worldwide': '', 'global': '',
}

_NORMALISE_RE = re.compile(r'[^a-z0-9 ]+')


def _norm_country(name: str) -> str:
    # Fold accents first: 'Türkiye' must normalise to 'turkiye', not 'trkiye'.
    folded = unicodedata.normalize('NFKD', name or '')
    folded = ''.join(ch for ch in folded if not unicodedata.combining(ch))
    text = _NORMALISE_RE.sub(' ', folded.strip().lower())
    text = ' '.join(text.split())
    if text.startswith('the '):
        text = text[4:]
    return text


def country_code(country: str) -> str:
    """ISO-3166 alpha-2 for a catalog country label ('' when unknown)."""
    key = _norm_country(country)
    if not key:
        return ''
    if key in _ISO:
        return _ISO[key]
    # Planted fallbacks: "republic of x", "x federation", "x islands"
    for prefix in ('republic of ', 'commonwealth of ', 'kingdom of ', 'federation of '):
        if key.startswith(prefix):
            return _ISO.get(key[len(prefix):], '')
    for suffix in (' federation', ' republic'):
        if key.endswith(suffix):
            return _ISO.get(key[:-len(suffix)], '')
    return ''


def flag(country: str) -> str:
    """Unicode flag emoji for a country label, or 🌐 when it has no flag."""
    code = country_code(country)
    if not code or len(code) != 2:
        normalised = _norm_country(country)
        if normalised in ('international', 'unknown', 'worldwide', 'global', ''):
            return '🌐'
        return '🌐'
    base = 0x1F1E6
    return ''.join(chr(base + (ord(ch) - ord('A'))) for ch in code.upper())


def country_badge(country: str) -> str:
    """'🇲🇾 Malaysia' / '🌐 International' — always safe to print."""
    name = ' '.join((country or '').split()) or 'International'
    return f"{flag(country)} {name}"


# --------------------------------------------------------------------------- #
# Numbers, times, bars
# --------------------------------------------------------------------------- #

def fmt_int(value) -> str:
    try:
        return f"{int(value):,}"
    except (TypeError, ValueError):
        return '0'


def compact(value) -> str:
    """1_234 -> '1.2k', 3_400_000 -> '3.4M'."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return '0'
    for limit, suffix in ((1_000_000_000, 'B'), (1_000_000, 'M'), (1_000, 'k')):
        if abs(number) >= limit:
            head = number / limit
            text = f"{head:.1f}".rstrip('0').rstrip('.')
            return f"{text}{suffix}"
    return fmt_int(number)


def duration(seconds) -> str:
    """'45s', '12m 05s', '3h 07m', '2d 04h' — never '0h 0m 0s'."""
    try:
        total = max(0, int(seconds))
    except (TypeError, ValueError):
        return '0s'
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    mins, secs = divmod(rem, 60)
    if days:
        return f"{days}d {hours:02d}h"
    if hours:
        return f"{hours}h {mins:02d}m"
    if mins:
        return f"{mins}m {secs:02d}s"
    return f"{secs}s"


def bar(percent: float, width: int = 12, filled: str = '▰', empty: str = '▱') -> str:
    """A text progress bar. Always `width` glyphs wide, clamped 0-100."""
    width = max(1, min(40, int(width)))
    try:
        pct = float(percent)
    except (TypeError, ValueError):
        pct = 0.0
    pct = max(0.0, min(100.0, pct))
    full = int(round(pct / 100.0 * width))
    return filled * full + empty * (width - full)


def pct_label(percent: float) -> str:
    try:
        return f"{int(round(float(percent)))}%"
    except (TypeError, ValueError):
        return '0%'


def relative(unix_ts: Optional[float]) -> str:
    """Discord relative timestamp, or a dash when there is no timestamp."""
    if not unix_ts:
        return '—'
    return f"<t:{int(float(unix_ts))}:R>"


def short_time(unix_ts: Optional[float]) -> str:
    if not unix_ts:
        return '—'
    return f"<t:{int(float(unix_ts))}:t>"


def uptime_since(started: Optional[float], now: Optional[float] = None) -> str:
    if not started:
        return 'just started'
    now = now if now is not None else _dt.datetime.now(_dt.timezone.utc).timestamp()
    return duration(max(0, now - float(started)))


def latency_grade(ms: float) -> tuple[str, str]:
    """('🟢 Excellent', 'live') for a gateway latency in milliseconds."""
    try:
        value = float(ms)
    except (TypeError, ValueError):
        value = 9999.0
    if math.isnan(value) or math.isinf(value):
        value = 9999.0  # discord.py reports NaN latency before the gateway is ready
    if value < 80:
        return f"{'🟢'} Excellent · {value:.0f} ms", 'live'
    if value < 180:
        return f"{'🟡'} Good · {value:.0f} ms", 'warning'
    if value < 400:
        return f"{'🟠'} Fair · {value:.0f} ms", 'warning'
    return f"{'🔴'} Poor · {value:.0f} ms", 'danger'


# --------------------------------------------------------------------------- #
# Text shaping
# --------------------------------------------------------------------------- #

_MD_ESCAPE_RE = re.compile(r'([\\*_~`|>])')


def clean_text(text: str) -> str:
    """Collapses tabs/odd whitespace from catalog data into single spaces."""
    return ' '.join(str(text or '').split())


def escape_md(text: str) -> str:
    """Escapes inline Discord markdown so catalog text cannot restyle a line.

    Use this when the caller already puts text after a prefix (a number, a bullet,
    bold markers); a leading '#' is then harmless and is left readable.
    """
    return _MD_ESCAPE_RE.sub(r'\\\1', '' if text is None else str(text))


def escape_block(text: str) -> str:
    """escape_md plus line-start escaping, for text that begins a line/field."""
    lines = []
    for line in escape_md(text).split('\n'):
        lines.append('\\' + line if line[:1] in ('#', '>', '-', '=') else line)
    return '\n'.join(lines)


_YEARER_RE = re.compile(r'^(\d{2,4})er$')
_YEARS_RE = re.compile(r'^(\d{4})$')


def canonical_tag(tag: str) -> str:
    """Normalises decade/style synonyms so '60''s, '60s' and '60er' collapse."""
    text = ' '.join(str(tag or '').split())
    if not text:
        return ''
    key = text.casefold().replace('\u2019', "'")
    key = re.sub(r"(\d)'s\b", r'\1s', key)      # 60's -> 60s
    m = _YEARER_RE.match(key)
    if m:                                        # German 70er -> 70s
        key = f"{m.group(1)}s"
    m = _YEARS_RE.match(key)
    if m:                                        # 1980 -> 1980s
        key = f"{m.group(1)}s"
    return key


def truncate(text: str, limit: int, suffix: str = '…') -> str:
    text = '' if text is None else str(text)
    if len(text) <= limit:
        return text
    return text[: max(0, limit - len(suffix))] + suffix


def normalised_tags(items: Iterable[str], limit: int = 4) -> list:
    """Cleans a tag list: trims, collapses decade synonyms, preserves order."""
    seen, out = set(), []
    for raw in items or []:
        text = ' '.join(str(raw).split())
        key = canonical_tag(text)
        if not text or key in seen:
            continue
        seen.add(key)
        out.append(text)
        if len(out) >= limit:
            break
    return out


def chips(items: Iterable[str], limit: int = 4, prefix: str = '') -> str:
    """'Pop · Chill · 2010s' from a tag iterable (deduped, truncated)."""
    out = normalised_tags(items, limit=limit)
    return prefix + ' · '.join(out) if out else ''


def station_meta(data: Optional[dict], max_tags: int = 3) -> str:
    """'🇲🇾 Malaysia · Pop · Chill' — the standard one-line station subtitle."""
    data = data or {}
    parts = []
    country = (data.get('country') or '').strip()
    if country:
        parts.append(country_badge(country))
    tags = chips(data.get('tags') or [], limit=max_tags)
    if tags:
        parts.append(tags)
    return ' · '.join(parts)


def station_option_label(name: str, data: Optional[dict], limit: int = 100) -> str:
    """Select-menu label: '🇲🇾 Name · Pop' trimmed to Discord's 100 chars."""
    data = data or {}
    country = (data.get('country') or '').strip()
    badge = flag(country) + ' ' if country else ''
    return truncate(f"{badge}{name}", limit)


def station_option_desc(data: Optional[dict], limit: int = 100) -> str:
    data = data or {}
    bits = []
    country = (data.get('country') or '').strip()
    if country:
        bits.append(country)
    tags = chips(data.get('tags') or [], limit=3)
    if tags:
        bits.append(tags)
    if data.get('is_featured'):
        bits.append('featured')
    return truncate(' · '.join(bits) or 'No metadata', limit)


# --------------------------------------------------------------------------- #
# Embed primitives
# --------------------------------------------------------------------------- #

FOOTER = "Yuzu Radio"


def base_embed(*, title: str = '', description: str = '', colour_name: str = 'brand',
               footer: str = '', thumbnail: Optional[str] = None,
               timestamp: bool = True, url: Optional[str] = None) -> discord.Embed:
    """Standard embed: palette colour, brand footer, optional safe thumbnail."""
    embed = discord.Embed(title=truncate(title, 256) if title else None,
                          description=truncate(description, 4096) if description else None,
                          colour=colour(colour_name), url=url)
    if timestamp:
        embed.timestamp = _dt.datetime.now(_dt.timezone.utc)
    if footer:
        embed.set_footer(text=truncate(footer, 2048))
    else:
        embed.set_footer(text=FOOTER)
    if thumbnail and str(thumbnail).startswith(('http://', 'https://')):
        try:
            embed.set_thumbnail(url=thumbnail)
        except Exception:
            pass
    return embed


def add_field(embed: discord.Embed, name: str, value: str, inline: bool = True):
    """add_field that respects Discord's 25-field / 256-name / 1024-value caps."""
    if len(embed.fields) >= 25:
        return embed
    embed.add_field(name=truncate(name, 256) or '—',
                    value=truncate(value or '—', 1024), inline=inline)
    return embed


def notice(title: str, body: str = '', *, kind: str = 'info', footer: str = '') -> discord.Embed:
    """Small single-purpose embed for confirmations and errors.

    kind: brand | live | info | warning | danger | gold | ai | pink
    """
    icons = {'live': '✅', 'danger': '❌', 'warning': '⚠️', 'info': 'ℹ️',
             'brand': '✨', 'gold': '⭐', 'ai': '🧠', 'pink': '💌'}
    heading = f"{icons.get(kind, '✨')} {title}".strip()
    return base_embed(title=heading, description=body, colour_name=kind, footer=footer)


def error_embed(title: str = "That didn't work", body: str = '', hint: str = '',
                footer: str = '') -> discord.Embed:
    text = body or ''
    if hint:
        text = f"{text}\n\n{hint}" if text else hint
    return notice(title, text, kind='danger', footer=footer or "Try again, or check /help")


def progress_field(embed: discord.Embed, label: str, percent: float, *, width: int = 12,
                   note: str = '', inline: bool = True):
    value = f"{bar(percent, width)} `{pct_label(percent)}`"
    if note:
        value += f"\n{note}"
    return add_field(embed, label, value, inline=inline)


def stat_field(embed: discord.Embed, label: str, value: str, note: str = '', inline: bool = True):
    text = f"**{value}**" + (f"\n{note}" if note else '')
    return add_field(embed, label, text, inline=inline)


def health_bar(alive: int, known: int, width: int = 12) -> str:
    """Bar + counts for the station health cache."""
    try:
        known = max(0, int(known))
        alive = max(0, int(alive))
    except (TypeError, ValueError):
        return '—'
    pct = (alive / known * 100.0) if known else 100.0
    return f"{bar(pct, width)} `{pct:.0f}%`\n{alive:,} alive · {max(0, known - alive):,} dead"


def page_bar(page: int, total_pages: int, width: int = 10) -> str:
    """'▰▰▱▱▱▱▱▱ 2/7' — 0-based page index in, 1-based label out."""
    total_pages = max(1, int(total_pages))
    page = max(0, min(int(page), total_pages - 1))
    filled = max(1, math.ceil((page + 1) / total_pages * width))
    return f"{'▰' * filled}{'▱' * (width - filled)} `{page + 1}/{total_pages}`"


def ranked_rows(rows: Sequence[tuple], start: int = 1, limit: int = 25) -> str:
    """Numbered list with medal glyphs for the first three places."""
    medals = {1: '🥇', 2: '🥈', 3: '🥉'}
    lines = []
    for offset, row in enumerate(list(rows)[:limit]):
        position = start + offset
        badge = medals.get(position, f"`{position:02d}`")
        lines.append(f"{badge} {row}")
    return '\n'.join(lines)


def full_bar_label(kind: str) -> tuple[str, str]:
    """Human label + colour for a playback state ('playing'/'paused'/'idle')."""
    return {
        'playing': (f"{ICONS['play']} Playing", 'live'),
        'paused': (f"{ICONS['pause']} Paused", 'paused'),
        'idle': (f"{ICONS['moon']} Idle", 'idle'),
    }.get(kind, (f"{ICONS['dot']} Unknown", 'idle'))
