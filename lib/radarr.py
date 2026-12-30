#!/usr/bin/env python3
import requests

from .config import config
from .logger import Logger


class Radarr(object):
    def __init__(self):
        self.log = Logger(__name__)
        self.radarr = config.radarr

        if not self.radarr:
            self.log.warning("Radarr configuration not found.")
            return

        self.url = self.radarr["url"].rstrip("/")
        self.session = requests.Session()
        self.session.headers["X-Api-Key"] = self.radarr["api_key"]

    def unmonitor(self, watched):
        """watched: [{title, year, imdb, tmdb}] of played movies."""
        if not watched or not self.radarr:
            return

        response = self.session.get(f"{self.url}/api/v3/movie", timeout=120)
        if response.status_code == 401:
            raise Exception("Unauthorized request to Radarr API. Check the api_key.")
        response.raise_for_status()
        movies = [m for m in response.json() if m.get("monitored")]
        by_tmdb = {m["tmdbId"]: m for m in movies if m.get("tmdbId")}
        by_imdb = {m["imdbId"]: m for m in movies if m.get("imdbId")}
        by_title = {
            (m["title"].lower(), m.get("year")): m for m in movies if m.get("title")
        }
        # Activity-log entries carry no year: match on the title alone
        by_name = {m["title"].lower(): m for m in movies if m.get("title")}
        self.log.info(
            f"Radarr: {len(movies)} monitored movies, {len(watched)} played in Jellyfin"
        )

        matched = {}
        for w in watched:
            m = (
                (w.get("tmdb") and by_tmdb.get(w["tmdb"]))
                or (w.get("imdb") and by_imdb.get(w["imdb"]))
                or by_title.get(((w.get("title") or "").lower(), w.get("year")))
                or (not w.get("year") and by_name.get((w.get("title") or "").lower()))
            )
            if m:
                matched[m["id"]] = m

        if not matched:
            self.log.info("Radarr: no monitored movies to unmonitor")
            return
        for m in matched.values():
            self.log.info(f"Unmonitoring movie {m['title']} ({m.get('year')})")
        if config.dry_run:
            return

        r = self.session.put(
            f"{self.url}/api/v3/movie/editor",
            json={"movieIds": list(matched), "monitored": False},
            timeout=120,
        )
        if r.status_code not in (200, 202):
            raise Exception(f"Radarr editor failed {r.status_code}: {r.text[:300]}")
        self.log.info(f"Radarr: unmonitored {len(matched)} movies")
