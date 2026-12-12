"""
Read-only view of the torrent client, used to keep housekeeper away from
torrents that are not fully downloaded.

Talks to any client with a qBittorrent-compatible WebUI API (/api/v2/...),
for example qBittorrent itself or Hydranos.

Fail closed: if the client cannot be reached, the login fails or the answer
looks wrong, `load()` returns False and callers must skip the seeding folder.
"""
import os
import unicodedata

import requests

from .config import config
from .logger import Logger


class TorrentClient:
    def __init__(self):
        self.log = Logger(__name__)
        try:
            self.settings = config.torrent_client or {}
        except ValueError as e:
            # Incomplete config: treated like an unreachable client (fail closed)
            self.log.error(str(e))
            self.settings = {}
        self.session = requests.Session()
        self.loaded = False
        self.torrents = []
        # Real paths (local view) of finished and unfinished torrent payloads
        self.complete_paths = set()
        self.incomplete_paths = set()

    # ---------- API ----------

    def _url(self, path):
        return self.settings["url"].rstrip("/") + path

    def _login(self):
        # qBittorrent-style login. Hydranos also accepts any username with
        # the API key as password. It always answers HTTP 200, so check the body.
        r = self.session.post(
            self._url("/api/v2/auth/login"),
            data={
                "username": self.settings.get("username") or "housekeeper",
                "password": self.settings["password"],
            },
            headers={"Referer": self.settings["url"]},
            timeout=15,
        )
        if r.status_code != 200 or r.text.strip() != "Ok.":
            raise RuntimeError(f"login failed (HTTP {r.status_code})")

    def _torrents(self):
        r = self.session.get(self._url("/api/v2/torrents/info"), timeout=30)
        r.raise_for_status()
        data = r.json()
        if not isinstance(data, list):
            raise RuntimeError("unexpected torrents/info answer")
        return data

    def files(self, torrent_hash):
        """Files of one torrent: name (relative to save_path), size, progress."""
        r = self.session.get(
            self._url("/api/v2/torrents/files"), params={"hash": torrent_hash}, timeout=30
        )
        r.raise_for_status()
        return r.json()

    # ---------- paths ----------

    def _local_path(self, p):
        """Translate a path as the client sees it into a path on this machine."""
        if not p:
            return None
        for m in self.settings.get("path_map") or []:
            remote = m["remote"].rstrip("/")
            if p == remote or p.startswith(remote + "/"):
                p = m["local"].rstrip("/") + p[len(remote):]
                break
        return self._norm(p)

    @staticmethod
    def _norm(p):
        # macOS over SMB returns decomposed accents (NFD), the client sends NFC:
        # compare both in NFC so "è" matches "è"
        return unicodedata.normalize("NFC", os.path.realpath(p)).rstrip("/")

    @staticmethod
    def _is_complete(t):
        # Do not trust `state`: Hydranos reports checkingDL for complete
        # torrents too. Use progress and amount_left only.
        try:
            progress = float(t.get("progress", 0))
        except (TypeError, ValueError):
            return False
        amount_left = t.get("amount_left")
        return progress >= 1.0 and (amount_left is None or int(amount_left) == 0)

    def load(self):
        """Fetch the torrent list. Returns False (fail closed) on any problem."""
        if not self.settings:
            self.log.error("torrent_client is not configured.")
            return False
        try:
            self._login()
            torrents = self._torrents()
        except Exception as e:
            self.log.error(f"Torrent client not usable ({self.settings.get('url')}): {e!r}")
            return False

        self.torrents = torrents
        for t in torrents:
            paths = {self._local_path(t.get("content_path"))}
            if t.get("save_path") and t.get("name"):
                paths.add(self._local_path(os.path.join(t["save_path"], t["name"])))
            paths.discard(None)
            target = self.complete_paths if self._is_complete(t) else self.incomplete_paths
            target.update(paths)

        self.loaded = True
        self.log.info(
            f"Torrent client: {len(torrents)} torrents, "
            f"{len(self.incomplete_paths)} unfinished paths protected."
        )
        return True

    # ---------- checks ----------

    @staticmethod
    def _related(a, b):
        # True if a and b are the same path, or one contains the other
        return a == b or a.startswith(b + "/") or b.startswith(a + "/")

    def is_safe(self, path):
        """
        True if `path` may be sorted or cleaned:
        - it does not touch any unfinished torrent (same path, inside it, or containing it), and
        - it belongs to a finished torrent, or it belongs to no torrent at all and
          torrent_client.unknown_items is "allow".
        """
        if not self.loaded:
            return False
        p = self._norm(path)
        if any(self._related(p, ip) for ip in self.incomplete_paths):
            return False
        if any(p == cp or p.startswith(cp + "/") for cp in self.complete_paths):
            return True
        return self.settings.get("unknown_items", "skip") == "allow"
