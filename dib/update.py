"""Update feed parsing and fetching.

The feed contract is documented in ``docs/UPDATE.md``. The top-level release is
authoritative; ``history`` is optional display-only data. The download link is
opened in the browser, never executed or written over the running executable.
"""
from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

from .config import INTERNAL_NAME

MAX_FEED_BYTES = 64 * 1024
MAX_NOTES = 4000
VERSION_PATTERN = re.compile(r'\d{1,6}\.\d{1,6}\.\d{1,6}')
NOTICE_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}')
NOTICE_URL = re.compile(r'https://(?:go\.liuxiaogang\.com/(?:iconfire|zmtq)'
                        r'|github\.com/liuxiaogang-com/[A-Za-z0-9][A-Za-z0-9_-]{0,99})')


def version_tuple(value):
    """Return ``(major, minor, patch)`` for a release version string."""
    if not isinstance(value, str) or not VERSION_PATTERN.fullmatch(value):
        raise ValueError('version must use major.minor.patch')
    return tuple(int(part) for part in value.split('.'))


def _valid_date(value):
    if isinstance(value, str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}( \d{2}:\d{2})?', value):
        try:
            datetime.fromisoformat(value)
            return True
        except ValueError:
            return False
    return False


def release_date(info):
    """Optional display date; malformed metadata must not block an update."""
    value = info.get('date')
    return {'date': value} if _valid_date(value) else {}


def _valid_notice(row):
    if not isinstance(row, dict):
        return False
    key, title, url = row.get('id'), row.get('title'), row.get('url')
    return (isinstance(key, str) and NOTICE_ID.fullmatch(key)
            and isinstance(title, str) and 0 < len(title) <= 32 and title.strip() and title.isprintable()
            and isinstance(url, str) and NOTICE_URL.fullmatch(url)
            and isinstance(row.get('pinned', False), bool) and _valid_date(row.get('date'))
            and ('expires' not in row or _valid_date(row['expires'])))


def _seen_ids(settings):
    seen = settings.get('notice_seen_ids')
    return seen if isinstance(seen, list) else []


def choose_notice(notices, settings):
    """Select at round end, so a feed fetched earlier cannot show an expired notice."""
    if settings.get('notice_day') == date.today().isoformat() or not isinstance(notices, list):
        return None
    seen = _seen_ids(settings)
    now = datetime.now(timezone(timedelta(hours=8))).strftime('%Y-%m-%d %H:%M')
    candidates = []
    for row in notices:
        if not _valid_notice(row) or row['id'] in seen or row['date'] > now:
            continue
        expires = row.get('expires')
        if expires and expires < now[:len(expires)]:
            continue
        candidates.append(row)

    def priority(row):
        published = row['date']
        return row.get('pinned', False), published if len(published) > 10 else published + ' 00:00'

    return max(candidates, default=None, key=priority)


def mark_notice_seen(notice, settings):
    """Commit only after the result window has actually displayed this notice."""
    seen = _seen_ids(settings)
    if _valid_notice(notice) and notice['id'] not in seen:
        settings.update(notice_seen_ids=[*seen, notice['id']], notice_day=date.today().isoformat())


def release_entries(info):
    """Return the display list: latest release first, then valid history entries."""
    latest = version_tuple(info['version'])
    entries = [{'version': info['version'], 'notes': info.get('notes', ''), **release_date(info)}]
    seen = {latest}
    history = info.get('history', [])
    if not isinstance(history, list):
        return entries
    for row in history[:100]:
        if not isinstance(row, dict):
            continue
        try:
            key = version_tuple(row.get('version'))
        except ValueError:
            continue
        notes = row.get('notes', '')
        if key >= latest or key in seen or not isinstance(notes, str) or len(notes) > MAX_NOTES:
            continue
        seen.add(key)
        entries.append({'version': row['version'], 'notes': notes, **release_date(row)})
    entries[1:] = sorted(entries[1:], key=lambda row: version_tuple(row['version']), reverse=True)
    return entries[:21]


def parse_update(data, current):
    """Parse a raw feed response. Returns a release dict, or None when up to date."""
    return _parse_feed(data, current)[0]


def _parse_feed(data, current):
    info = json.loads(data.decode('utf-8-sig'))
    if not isinstance(info, dict):
        raise ValueError('Update JSON must be an object')
    notices = info.get('notices')
    if not isinstance(notices, list):
        notices = []
    latest = version_tuple(info.get('version'))
    installed = version_tuple(current)
    if latest <= installed:
        return None, notices
    url = info.get('download_url', '')
    notes = info.get('notes', '')
    if not isinstance(url, str):
        raise ValueError('Invalid download URL')
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError('download_url must be an HTTPS URL')
    if not isinstance(notes, str) or len(notes) > MAX_NOTES:
        raise ValueError('notes must be text, up to 4000 characters')
    result = {'version': info['version'], 'download_url': url, 'notes': notes, **release_date(info)}
    if 'history' in info:
        result['history'] = release_entries(info)[1:]
    return result, notices


def download(url, limit, version):
    request = urllib.request.Request(
        url,
        headers={'User-Agent': f'DesktopIconBilliards/{version}', 'Cache-Control': 'no-cache'},
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError('Response is too large')
    return data


def fetch_update(url, current, *, source='startup', allow_insecure=False):
    """Return only the release, preserving the original update-check contract."""
    return fetch_feed(url, current, source=source, allow_insecure=allow_insecure)[0]


def fetch_feed(url, current, *, source='startup', allow_insecure=False):
    """Fetch a release and optional notice rows together. HTTP is only for local tests."""
    if not url:
        return None, []
    parsed = urllib.parse.urlsplit(url)
    scheme = parsed.scheme
    if scheme != 'https' and not (allow_insecure and scheme == 'http'):
        raise ValueError('Update URL must use HTTPS')
    if source not in ('startup', 'manual'):
        raise ValueError('Update source must be startup or manual')
    query = [(key, value) for key, value in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
             if key not in ('app', 'version', 'source')]
    query.extend((('app', INTERNAL_NAME), ('version', current), ('source', source)))
    url = urllib.parse.urlunsplit(parsed._replace(query=urllib.parse.urlencode(query)))
    return _parse_feed(download(url, MAX_FEED_BYTES, current), current)
