#!/usr/bin/env python3
import re

import requests

from .config import config
from .logger import Logger


PAGE_SIZE = 500


class Jellyfin(object):
    """Reads already-played movies and episodes from Jellyfin or a compatible server."""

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
        self._log_server()

    def _log_server(self):
        """Name and version of the server, so the log shows what answered."""
        try:
            info = self._get("/System/Info/Public")
            self.log.info(
                f"Media server: {info.get('ServerName', '?')} "
                f"{info.get('ProductName', '')} {info.get('Version', '?')}".replace("  ", " ")
            )
        except Exception as e:
            self.log.warning(f"Could not read the media server info: {e}")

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
        """All items, fetched PAGE_SIZE at a time until TotalRecordCount is reached."""
        items, start = [], 0
        while True:
            data = self._get(
                f"/Users/{user_id}/Items",
                IncludeItemTypes=types,
                Recursive="true",
                Fields=fields,
                StartIndex=start,
                Limit=PAGE_SIZE,
                **({"IsPlayed": "true"} if played else {}),
            )
            page = data.get("Items", [])
            items += page
            total = data.get("TotalRecordCount", len(items))
            start += len(page)
            if not page or start >= total:
                return items

    def _total(self, user_id, types):
        """How many items of this type the server has, played or not."""
        data = self._get(
            f"/Users/{user_id}/Items",
            IncludeItemTypes=types, Recursive="true", StartIndex=0, Limit=1,
        )
        return data.get("TotalRecordCount", 0)

    def _suspicious_zero(self, kind, types):
        """True when nothing is played although the server has items: do not act on that."""
        total = sum(self._total(u["Id"], types) for u in self._users())
        if total:
            self.log.warning(
                f"Media server reports {total} {kind} but none are played. "
                f"Skipping the unmonitor step (is the played state missing on this server?)"
            )
        return bool(total)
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
        if not movies:
            self._suspicious_zero("movies", "Movie")
        # Played flags vanish when the file is deleted, the activity log does not
        logged = self._finished_from_log()
        known = {(m["title"] or "").lower() for m in movies.values()}
        extra = [m for m in logged if m["title"].lower() not in known]
        self.log.info(f"Jellyfin: {len(extra)} more finished titles from the activity log")
        return list(movies.values()) + extra

    def _finished_from_log(self):
        """Titles finished by the selected users, from the activity log (no IDs, may hold episodes)."""
        names = {u["Name"].lower() for u in self._users()}
        try:
            entries = self._get(
                "/System/ActivityLog/Entries", startIndex=0, limit=100000
            ).get("Items", [])
        except Exception as e:
            self.log.warning(f"Could not read the Jellyfin activity log: {e}")
            return []
        found = {}
        for e in entries:
            if e.get("Type") != "VideoPlaybackStopped":
                continue
            m = re.match(r"^(\S+) has finished playing (.+)$", e.get("Name") or "")
            if not m or m.group(1).lower() not in names:
                continue
            title = m.group(2).rsplit(" on ", 1)[0].strip()  # drop the device name
            y = re.search(r"\s*\((\d{4})\)$", title)
            year = int(y.group(1)) if y else None
            title = title[: y.start()] if y else title
            found[(title.lower(), year)] = {
                "title": title, "year": year, "imdb": None, "tmdb": None,
            }
        return list(found.values())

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
        if not total:
            self._suspicious_zero("episodes", "Episode")
        return list(series.values())
