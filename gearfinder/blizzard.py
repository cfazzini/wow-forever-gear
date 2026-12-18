"""Blizzard Battle.net API client for WoW Forever: OAuth, retries, and the
character-profile and item endpoints the gear finder uses.

    GET /profile/wow/character/{first}-{surname}[/equipment|/specializations|...]
        namespace profile-forever-{region}
    GET /data/wow/item/{id}   namespace static-forever-{region}
"""
from __future__ import annotations

import time

import requests


class BlizzardError(RuntimeError):
    def __init__(self, msg: str, status: int | None = None):
        super().__init__(msg)
        self.status = status


class Blizzard:
    def __init__(self, client_id: str, client_secret: str, region: str = "us",
                 locale: str = "en_US", timeout: int = 60):
        if not client_id or not client_secret:
            raise BlizzardError(
                "Missing Blizzard API credentials. Create a free client at "
                "https://develop.battle.net and set BLIZZARD_CLIENT_ID / "
                "BLIZZARD_CLIENT_SECRET (or fill [blizzard] in config.toml).")
        self.client_id = client_id
        self.client_secret = client_secret
        self.region = region.lower()
        self.locale = locale
        self.timeout = timeout
        self.session = requests.Session()
        self._token: str | None = None
        self._token_expiry = 0.0

    # -- namespaces -------------------------------------------------------
    @property
    def dynamic_ns(self) -> str:
        return f"dynamic-forever-{self.region}"

    @property
    def static_ns(self) -> str:
        return f"static-forever-{self.region}"

    # -- auth -------------------------------------------------------------
    def _get_token(self) -> str:
        if self._token and time.time() < self._token_expiry - 60:
            return self._token
        r = self.session.post(
            "https://oauth.battle.net/token",
            data={"grant_type": "client_credentials"},
            auth=(self.client_id, self.client_secret),
            timeout=self.timeout,
        )
        if r.status_code != 200:
            raise BlizzardError(f"OAuth failed ({r.status_code}): {r.text[:200]}")
        body = r.json()
        self._token = body["access_token"]
        self._token_expiry = time.time() + body.get("expires_in", 3600)
        return self._token

    # -- core GET with retry ---------------------------------------------
    def get(self, path: str, namespace: str, if_modified_since: str | None = None,
            **params):
        """Returns (json_or_None, last_modified_header). json is None on 304."""
        url = f"https://{self.region}.api.blizzard.com{path}"
        params = {"namespace": namespace, "locale": self.locale, **params}
        headers = {"Authorization": f"Bearer {self._get_token()}"}
        if if_modified_since:
            headers["If-Modified-Since"] = if_modified_since
        delay = 2.0
        for attempt in range(6):
            try:
                r = self.session.get(url, params=params, headers=headers,
                                     timeout=self.timeout)
            except (requests.ConnectionError, requests.Timeout):
                # e.g. connections left dead by a suspend/resume: retry
                self.session.close()
                time.sleep(delay)
                delay *= 2
                continue
            if r.status_code == 304:
                return None, r.headers.get("Last-Modified", if_modified_since)
            if r.status_code == 200:
                return r.json(), r.headers.get("Last-Modified")
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(delay)
                delay *= 2
                continue
            if r.status_code == 401 and attempt == 0:
                self._token = None
                headers["Authorization"] = f"Bearer {self._get_token()}"
                continue
            raise BlizzardError(f"GET {path} -> {r.status_code}: {r.text[:200]}", r.status_code)
        raise BlizzardError(f"GET {path} kept failing (rate limited / server error)")

    # -- characters (profile-forever-{region}) ---------------------------
    # Forever characters have no realm: they're addressed by a lowercase
    # "{first}-{surname}" slug, e.g. /profile/wow/character/fuzz-dio/equipment.
    # A character only appears after it reaches level 10 and logs out.
    @property
    def profile_ns(self) -> str:
        return f"profile-forever-{self.region}"

    def character(self, slug: str, part: str = "") -> dict:
        path = f"/profile/wow/character/{slug}" + (f"/{part}" if part else "")
        data, _ = self.get(path, self.profile_ns)
        return data

    def item(self, item_id: int) -> dict:
        """Forever's static data is missing some old items (e.g. 647 Destiny);
        fall back to Classic Era's, which has them."""
        try:
            data, _ = self.get(f"/data/wow/item/{item_id}", self.static_ns)
        except BlizzardError as e:
            if e.status != 404:
                raise
            data, _ = self.get(f"/data/wow/item/{item_id}",
                               f"static-classic1x-{self.region}")
        return data
