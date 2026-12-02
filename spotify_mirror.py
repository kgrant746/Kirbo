"""Publish and maintain Spotify copies of explicitly selected Kirbo playlists."""
import asyncio
import hashlib
import json
import logging
import re
import time
import unicodedata
from urllib.parse import urlencode

import aiohttp

from music_service import LYRICS_SUFFIX


ACCOUNTS = 'https://accounts.spotify.com'
API = 'https://api.spotify.com/v1'
SPOTIFY_ID = re.compile(r'[a-zA-Z0-9]{22}')
SCOPES = 'playlist-modify-public user-read-private'
log = logging.getLogger(__name__)


def normalized(value):
    value = unicodedata.normalize('NFKD', value.casefold())
    return ''.join(char for char in value if char.isalnum())


def song_identity(row):
    title = LYRICS_SUFFIX.sub('', row['title']).strip()
    parts = re.split(r'\s+-\s+|\s*[–—]\s*', title, maxsplit=1)
    if len(parts) == 2:
        return parts[1], parts[0]
    return title, row.get('artist') or ''


def best_match(title, artist, duration, candidates):
    if not title or not artist:
        return None
    expected_artists = {normalized(name) for name in re.split(r',\s+|\s+feat\.?\s+', artist, flags=re.I)}
    duration = duration if isinstance(duration, (int, float)) else 0
    ranked = []
    for song in candidates:
        identifier = song.get('id') or ''
        artists = {normalized(item['name']) for item in song.get('artists', [])}
        if not SPOTIFY_ID.fullmatch(identifier) or normalized(song['name']) != normalized(title):
            continue
        if not artists & expected_artists or song.get('is_playable') is False:
            continue
        seconds = song.get('duration_ms', 0) / 1000
        difference = abs(seconds - duration) if seconds and duration else 0
        if difference <= 15:
            ranked.append((not expected_artists.issubset(artists), difference, identifier))
    return min(ranked)[2] if ranked else None


class SpotifyError(Exception):
    def __init__(self, status, retry_after=0):
        super().__init__(status)
        self.status = status
        self.retry_after = retry_after


class SpotifyMirror:
    def __init__(self, music, redirect):
        self.music, self.redirect = music, redirect
        self.db = music.store.db
        self.db.execute('CREATE TABLE IF NOT EXISTS spotify_mirrors (playlist_id TEXT PRIMARY KEY, data TEXT NOT NULL)')
        self.db.commit()
        self.lock = asyncio.Lock()
        self.wake = asyncio.Event()
        self.task = None
        self.backoff_until = 0
        self.failed = set()
        self.unmatched_versions = {}
        self.retry_at = {}

    def authorization_url(self, state):
        return ACCOUNTS + '/authorize?' + urlencode(dict(
            client_id=self.music.config.SPOTIFY_CLIENT_ID, redirect_uri=self.redirect,
            response_type='code', scope=SCOPES, state=state, show_dialog='true',
        ))

    def owner(self):
        row = self.db.execute("SELECT value FROM settings WHERE key='spotify_mirror_owner'").fetchone()
        return json.loads(row[0]) if row else {}

    def save_owner(self, owner):
        self.db.execute("INSERT OR REPLACE INTO settings VALUES('spotify_mirror_owner',?)", (json.dumps(owner),))
        self.db.commit()

    async def disconnect(self):
        async with self.lock:
            owner = self.owner()
            if owner:
                self.save_owner({'account': owner['account']})

    async def token(self, fields):
        auth = aiohttp.BasicAuth(self.music.config.SPOTIFY_CLIENT_ID, self.music.config.SPOTIFY_CLIENT_SECRET)
        async with self.http.post(ACCOUNTS + '/api/token', data=fields, auth=auth, allow_redirects=False) as response:
            data = await response.json()
            if response.status != 200:
                raise SpotifyError('invalid_grant' if data.get('error') == 'invalid_grant' else response.status)
        return dict(access=data['access_token'], refresh=data.get('refresh_token'),
                    expires=time.time() + data['expires_in'])

    async def request(self, method, path, *, access=None, params=None, body=None):
        if access is None:
            access = await self.access()
        async with self.http.request(method, API + path, headers={'Authorization': 'Bearer ' + access},
                                     params=params, json=body, allow_redirects=False) as response:
            if response.status >= 300:
                retry_after = response.headers.get('Retry-After', '')
                raise SpotifyError(response.status, int(retry_after) if retry_after.isdecimal() else 0)
            return await response.json() if await response.read() else None

    async def connect(self, code):
        async with self.lock:
            token = await self.token(dict(grant_type='authorization_code', redirect_uri=self.redirect, code=code))
            profile = await self.request('GET', '/me', access=token['access'])
            account = profile.get('account_id') or profile['id']
            owner = self.owner()
            if owner and owner['account'] != account:
                raise ValueError('Sign in with the Spotify account already connected to Kirbo.')
            if not token['refresh']:
                raise ValueError('Spotify did not grant access to keep playlists synced.')
            self.save_owner(dict(token, account=account))
            self.wake.set()

    async def access(self):
        owner = self.owner()
        if not owner.get('refresh'):
            raise ValueError('Connect Kirbo’s Spotify publishing account first.')
        if owner['expires'] <= time.time() + 60:
            try:
                token = await self.token(dict(grant_type='refresh_token', refresh_token=owner['refresh']))
            except SpotifyError as error:
                if error.status == 'invalid_grant':
                    self.save_owner({'account': owner['account']})
                raise
            token['refresh'] = token['refresh'] or owner['refresh']
            owner.update(token)
            self.save_owner(owner)
        return owner['access']

    def mirrors(self):
        return {ident: json.loads(data) for ident, data in self.db.execute('SELECT playlist_id,data FROM spotify_mirrors')}

    def save_mirror(self, ident, mirror):
        self.db.execute('INSERT OR REPLACE INTO spotify_mirrors VALUES(?,?)', (ident, json.dumps(mirror)))
        self.db.commit()

    def public_state(self):
        return {ident: dict(id=mirror['id'], ready='version' in mirror, skipped=mirror.get('skipped', 0),
                            failed=ident in self.failed)
                for ident, mirror in self.mirrors().items()}

    async def publish(self, ident, revision):
        async with self.lock:
            playlist = self.music.store.playlist(ident)
            if not playlist or playlist['id'] != ident or playlist['revision'] != revision:
                raise ValueError('Playlist changed. Review it and try again.')
            if ident in self.mirrors():
                self.wake.set()
                return
            if not playlist['tracks']:
                raise ValueError('Add a song before publishing to Spotify.')
            if time.monotonic() < self.backoff_until:
                raise ValueError('Spotify is busy. Try publishing again later.')
            try:
                remote = await self.request('POST', '/me/playlists', body=dict(
                    name=playlist['name'], public=True, description='Synced from Kirbo · https://kirbo.bot',
                ))
            except (SpotifyError, aiohttp.ClientError, asyncio.TimeoutError) as error:
                self.backoff_until = time.monotonic() + max(10, getattr(error, 'retry_after', 0))
                raise ValueError('Spotify could not create the playlist. Check the publishing account and try again.') from error
            remote_id = (remote or {}).get('id', '')
            if not SPOTIFY_ID.fullmatch(remote_id):
                raise ValueError('Spotify did not return a playlist link.')
            if not self.music.store.playlist(ident):
                raise ValueError('The Kirbo playlist was removed while publishing. The Spotify copy is in Your Library.')
            self.save_mirror(ident, {'id': remote_id})
            self.wake.set()

    async def sync(self, playlist, mirror):
        songs = [[row.get('spotify_id'), *song_identity(row), row.get('duration')] for row in playlist['tracks']]
        version = hashlib.sha256(json.dumps([playlist['name'], songs]).encode()).hexdigest()
        if version == mirror.get('version'):
            return False
        if self.unmatched_versions.get(playlist['id']) == version:
            return False
        keys = {json.dumps([title, artist, duration]) for spotify_id, title, artist, duration in songs if not spotify_id}
        cached = {key: value for key, value in mirror.get('matches', {}).items() if key in keys}
        matches = {}
        uris = []
        lookups = 0
        try:
            for spotify_id, title, artist, duration in songs:
                if not SPOTIFY_ID.fullmatch(spotify_id or ''):
                    key = json.dumps([title, artist, duration])
                    if key not in cached and title and artist:
                        if lookups == 10:
                            return False
                        data = await self.request('GET', '/search', params={
                            'q': f'track:{title} artist:{artist}', 'type': 'track', 'limit': 10,
                        })
                        cached[key] = best_match(title, artist, duration, data['tracks']['items'])
                        lookups += 1
                    spotify_id = matches[key] = cached.get(key)
                if spotify_id:
                    uris.append('spotify:track:' + spotify_id)
        finally:
            if cached != mirror.get('matches', {}) and self.music.store.playlist(playlist['id']):
                self.save_mirror(playlist['id'], dict(mirror, matches=cached))
        if not self.music.store.playlist(playlist['id']):
            return False
        if not uris and songs:
            self.unmatched_versions[playlist['id']] = version
            self.failed.add(playlist['id'])
            return True
        path = f"/playlists/{mirror['id']}"
        if mirror.get('name') != playlist['name']:
            await self.request('PUT', path, body={'name': playlist['name']})
        if uris != mirror.get('uris'):
            await self.request('PUT', path + '/items', body={'uris': uris[:100]})
            for offset in range(100, len(uris), 100):
                await self.request('POST', path + '/items', body={'uris': uris[offset:offset + 100]})
        if self.music.store.playlist(playlist['id']):
            self.save_mirror(playlist['id'], dict(mirror, version=version, name=playlist['name'],
                                                 matches=matches, skipped=len(songs) - len(uris), uris=uris))
        self.failed.discard(playlist['id'])
        self.unmatched_versions.pop(playlist['id'], None)
        return True

    async def run(self):
        while True:
            self.wake.clear()
            if self.owner().get('refresh') and time.monotonic() >= self.backoff_until:
                ident = None
                try:
                    async with self.lock:
                        mirrors = self.mirrors()
                        for playlist in self.music.store.playlists():
                            ident = playlist['id']
                            if ident not in mirrors or time.monotonic() < self.retry_at.get(ident, 0):
                                continue
                            try:
                                updated = await self.sync(playlist, mirrors[ident])
                            except SpotifyError as error:
                                if error.status not in {403, 404}:
                                    raise
                                self.retry_at[ident] = time.monotonic() + 300
                                self.failed.add(ident)
                                updated = True
                            if updated:
                                self.music.changed()
                except (SpotifyError, aiohttp.ClientError, asyncio.TimeoutError, ValueError, KeyError) as error:
                    log.warning('Spotify playlist sync postponed (%s)', getattr(error, 'status', type(error).__name__))
                    if ident:
                        self.failed.add(ident)
                    self.music.changed()
                    self.backoff_until = time.monotonic() + max(60, getattr(error, 'retry_after', 0))
            try:
                await asyncio.wait_for(self.wake.wait(), 15)
            except asyncio.TimeoutError:
                pass
