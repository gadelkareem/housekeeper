#!/usr/bin/env python3
import requests

from .config import config
from .logger import Logger


class Sonarr(object):
    def __init__(self):
        self.log = Logger(__name__)
        self.sonarr = config.sonarr

        if not self.sonarr:
            self.log.warning("Sonarr configuration not found.")
            return

        self.url = self.sonarr["url"].rstrip("/")
        self.session = requests.Session()
        self.session.headers["X-Api-Key"] = self.sonarr["api_key"]

    def _get(self, path, **params):
        r = self.session.get(f"{self.url}{path}", params=params, timeout=120)
        if r.status_code == 401:
            raise Exception("Unauthorized request to Sonarr API. Check the api_key.")
        r.raise_for_status()
        return r.json()

    def unmonitor(self, watched):
        """watched: [{title, year, tvdb, imdb, tmdb, episodes:{(season, ep)}}]."""
        if not watched or not self.sonarr:
            return

        shows = self._get("/api/v3/series")
        by_tvdb = {s["tvdbId"]: s for s in shows if s.get("tvdbId")}
        by_imdb = {s["imdbId"]: s for s in shows if s.get("imdbId")}
        by_tmdb = {s["tmdbId"]: s for s in shows if s.get("tmdbId")}
        by_title = {(s["title"].lower(), s.get("year")): s for s in shows}
        self.log.info(
            f"Sonarr: {len(shows)} series, {len(watched)} with played episodes in Jellyfin"
        )

        episode_ids = []
        for w in watched:
            show = (
                (w.get("tvdb") and by_tvdb.get(w["tvdb"]))
                or (w.get("imdb") and by_imdb.get(w["imdb"]))
                or (w.get("tmdb") and by_tmdb.get(w["tmdb"]))
                or by_title.get(((w.get("title") or "").lower(), w.get("year")))
            )
            if not show:
                self.log.debug(f"Sonarr: no match for {w.get('title')}")
                continue
            eps = self._get("/api/v3/episode", seriesId=show["id"])
            for e in eps:
                if e.get("monitored") and (
                    e["seasonNumber"],
                    e["episodeNumber"],
                ) in w["episodes"]:
                    episode_ids.append(e["id"])
                    self.log.info(
                        f"Unmonitoring {show['title']} S{e['seasonNumber']:02d}E{e['episodeNumber']:02d}"
                    )

        if not episode_ids:
            self.log.info("Sonarr: no monitored episodes to unmonitor")
            return
        if config.dry_run:
            return
        for i in range(0, len(episode_ids), 500):
            r = self.session.put(
                f"{self.url}/api/v3/episode/monitor",
                json={"episodeIds": episode_ids[i : i + 500], "monitored": False},
                timeout=120,
            )
            if r.status_code not in (200, 202):
                raise Exception(f"Sonarr monitor failed {r.status_code}: {r.text[:300]}")
        self.log.info(f"Sonarr: unmonitored {len(episode_ids)} episodes")
