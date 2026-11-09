#!/usr/bin/env python3
import requests

from .config import config
from .logger import Logger


class Jellyfin(object):
    """Reads already-played movies and episodes from Jellyfin."""

    def __init__(self):
        self.log = Logger(__name__)
        self.cfg = config.jellyfin
        if not self.cfg:
            self.log.warning("Jellyfin configuration not found.")
            return
        self.url = self.cfg["url"].rstrip("/")
        self.session = requests.Session()
        self.session.headers["Authorization"] = (
            f'MediaBrowser Token="{self.cfg["api_key"]}"'
        )

    def _get(self, path, **params):
        r = self.session.get(f"{self.url}{path}", params=params, timeout=60)
        if r.status_code == 401:
            raise Exception("Unauthorized request to Jellyfin. Check the api_key.")
        r.raise_for_status()
        return r.json()

    def _users(self):
        users = self._get("/Users")
        wanted = [u.lower() for u in self.cfg.get("users", [])]
        if wanted:
            users = [u for u in users if u["Name"].lower() in wanted]
        if not users:
            raise Exception("No matching Jellyfin users found.")
        return users

    def _items(self, user_id, types, played=True, fields="ProviderIds"):
        data = self._get(
            f"/Users/{user_id}/Items",
            IncludeItemTypes=types,
            Recursive="true",
            Fields=fields,
            **({"IsPlayed": "true"} if played else {}),
        )
        return data.get("Items", [])

    @staticmethod
    def _ids(item):
        p = {k.lower(): v for k, v in (item.get("ProviderIds") or {}).items()}
        return {
            "imdb": p.get("imdb"),
            "tmdb": int(p["tmdb"]) if str(p.get("tmdb", "")).isdigit() else None,
            "tvdb": int(p["tvdb"]) if str(p.get("tvdb", "")).isdigit() else None,
        }

    def watched_movies(self):
        """Returns [{title, year, imdb, tmdb}] for movies played by any selected user."""
        movies = {}
        for user in self._users():
            for m in self._items(user["Id"], "Movie"):
                movies[m["Id"]] = {
                    "title": m.get("Name"),
                    "year": m.get("ProductionYear"),
                    **self._ids(m),
                }
        self.log.info(f"Jellyfin: {len(movies)} played movies")
        return list(movies.values())

    def watched_series(self):
        """Returns [{title, year, imdb, tmdb, tvdb, episodes:{(season, ep)}}]."""
        series = {}
        for user in self._users():
            shows = {
                s["Id"]: s for s in self._items(user["Id"], "Series", played=False)
            }
            for e in self._items(user["Id"], "Episode", fields="ProviderIds"):
                sid = e.get("SeriesId")
                season, num = e.get("ParentIndexNumber"), e.get("IndexNumber")
                if sid not in shows or season is None or num is None:
                    continue
                if sid not in series:
                    s = shows[sid]
                    series[sid] = {
                        "title": s.get("Name"),
                        "year": s.get("ProductionYear"),
                        **self._ids(s),
                        "episodes": set(),
                    }
                for n in range(num, (e.get("IndexNumberEnd") or num) + 1):
                    series[sid]["episodes"].add((season, n))
        total = sum(len(s["episodes"]) for s in series.values())
        self.log.info(f"Jellyfin: {total} played episodes in {len(series)} series")
        return list(series.values())
