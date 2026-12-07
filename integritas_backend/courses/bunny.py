"""Bunny Stream: video storage, encoding and playback for lesson and class videos.

Admins upload straight from the browser to Bunny with a short-lived signed ticket made here, so the
library's API key never leaves the server. Lessons keep the video's embed address
(https://player.mediadelivery.net/embed/{library}/{video}); before it reaches anyone the address is
signed with the library's token key, so a copied link stops working after a few hours.
"""
import hashlib
import re
import time

import requests
from django.conf import settings

API = 'https://video.bunnycdn.com'
TUS_ENDPOINT = API + '/tusupload'
EMBED_RE = re.compile(r'^https://(?:player|iframe)\.mediadelivery\.net/embed/(\d+)/([0-9a-fA-F-]{36})')
PLAY_HOURS = 6


def _lib():
    return str(getattr(settings, 'BUNNY_LIBRARY_ID', '') or '').strip()


def _key():
    return str(getattr(settings, 'BUNNY_API_KEY', '') or '').strip()


def _token_key():
    return str(getattr(settings, 'BUNNY_TOKEN_KEY', '') or '').strip()


def configured():
    return bool(_lib() and _key())


def _sha(s):
    return hashlib.sha256(s.encode()).hexdigest()


def embed_address(video_id, library_id=None):
    return f'https://player.mediadelivery.net/embed/{library_id or _lib()}/{video_id}'


def create_video(title):
    r = requests.post(
        f'{API}/library/{_lib()}/videos',
        headers={'AccessKey': _key(), 'Accept': 'application/json', 'Content-Type': 'application/json'},
        json={'title': (title or 'Lesson video')[:200]},
        timeout=30,
    )
    r.raise_for_status()
    return r.json()['guid']


def upload_ticket(video_id, hours=24):
    """What the browser needs to send one file to Bunny by resumable (tus) upload."""
    expires = int(time.time()) + hours * 3600
    return {
        'endpoint': TUS_ENDPOINT,
        'library_id': _lib(),
        'video_id': video_id,
        'expires': expires,
        'signature': _sha(f'{_lib()}{_key()}{expires}{video_id}'),
        'embed_url': embed_address(video_id),
    }


def video_status(video_id):
    """Bunny's processing state: 0 created, 1 uploaded, 2 processing, 3 transcoding, 4 finished, 5 error."""
    r = requests.get(f'{API}/library/{_lib()}/videos/{video_id}',
                     headers={'AccessKey': _key(), 'Accept': 'application/json'}, timeout=30)
    r.raise_for_status()
    d = r.json()
    return {'status': d.get('status'), 'encode_progress': d.get('encodeProgress'),
            'length_seconds': d.get('length'), 'title': d.get('title')}


def is_bunny(url):
    return bool(url and EMBED_RE.match(str(url)))


def signed(url, hours=PLAY_HOURS):
    """A Bunny embed address with a token that expires; any other address is returned unchanged."""
    m = EMBED_RE.match(str(url or ''))
    if not m:
        return url
    library_id, video_id = m.group(1), m.group(2)
    base = embed_address(video_id, library_id)
    token_key = _token_key()
    if not token_key:
        return base
    expires = int(time.time()) + hours * 3600
    return f'{base}?token={_sha(token_key + video_id + str(expires))}&expires={expires}'
