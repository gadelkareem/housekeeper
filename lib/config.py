import logging
import os

import yaml

ENV = os.environ.get("ENV", "nas")


class Config:
    def __init__(self):
        self.root_path = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        self.config = yaml.safe_load(open(os.path.join(self.root_path, "config.yaml")))
        env_config = self.config.get(ENV, {})
        # torrent_client is merged key by key, so a profile can change only the
        # url or path_map and keep the secret from the top level
        tc = dict(self.config.get("torrent_client") or {})
        tc.update(env_config.get("torrent_client") or {})
        self.config.update(env_config)
        if tc:
            self.config["torrent_client"] = tc

    @property
    def log_level(self):
        if "log_level" not in self.config or logging.getLevelName(
            self.config["log_level"].upper()
        ) not in [
            logging.DEBUG,
            logging.INFO,
            logging.WARNING,
            logging.ERROR,
            logging.CRITICAL,
        ]:
            raise ValueError(
                "Invalid log level. Set LOG_LEVEL to one of DEBUG, INFO, WARNING, ERROR, CRITICAL"
            )
        return self.config["log_level"].upper()

    @property
    def unsorted_media_dirs(self):
        if "unsorted_media_dirs" not in self.config:
            raise ValueError("unsorted_media_dirs config is not set.")
        for d in self.config["unsorted_media_dirs"]:
            if not os.path.exists(d):
                raise ValueError(f"Directory {d} does not exist.")
        return self.config["unsorted_media_dirs"]

    @property
    def media_dirs(self):
        if "media_dirs" not in self.config:
            raise ValueError("media_dirs config is not set.")
        for t in ["movies", "series", "documentaries", "unsorted"]:
            if t not in self.config["media_dirs"]:
                raise ValueError(f"{t} directory is not set in media_dirs config.")
            self.config["media_dirs"][t] = os.path.realpath(
                self.config["media_dirs"][t]
            ).rstrip("/")
            if not os.path.exists(self.config["media_dirs"][t]):
                raise ValueError(
                    f"{t} directory {self.config['media_dirs'][t]} does not exist."
                )

        return self.config["media_dirs"]

    @property
    def final_media_dirs(self):
        dirs = []
        for d in self.media_dirs.values():
            if d not in self.unsorted_media_dirs:
                dirs.append(d)

        return dirs

    def media_dir(self, kind):
        return self.media_dirs[kind] if kind in self.media_dirs else None

    @property
    def hd_media_file_size(self):
        return (
            self.config["hd_media_file_size"]
            if "hd_media_file_size" in self.config
            else 300000000
        )  # 300MB

    @property
    def fix_nas_permissions(self):
        return (
            self.config["fix_nas_permissions"]
            if "fix_nas_permissions" in self.config
            else None
        )

    @property
    def min_file_size(self):
        return (
            self.config["min_file_size"] if "min_file_size" in self.config else 50000000
        )  # 50MB

    @property
    def min_dir_size(self):
        return (
            self.config["min_dir_size"] if "min_dir_size" in self.config else 100000000
        )  # 100MB

    @property
    def jellyfin_nfo_fix(self):
        j = self.config.get("jellyfin_nfo_fix", None)
        if not j:
            return None
        if "text_replacements" not in j:
            raise ValueError("jellyfin_nfo_fix text_replacements is required.")
        return j

    @property
    def seeding_dir(self):
        return self.config["seeding_dir"] if "seeding_dir" in self.config else None

    @property
    def downloading_dir(self):
        # Where the torrent client keeps unfinished downloads. Never scanned.
        return self.config.get("downloading_dir", None)

    @property
    def torrent_client(self):
        t = self.config.get("torrent_client", None)
        if not t:
            return None
        t = dict(t)
        # The secret can live outside config.yaml
        env_secret = os.environ.get("HOUSEKEEPER_TORRENT_PASSWORD")
        if env_secret:
            t["password"] = env_secret
        if not t.get("url") or not t.get("password"):
            raise ValueError(
                "torrent_client url and password (or HOUSEKEEPER_TORRENT_PASSWORD) are required."
            )
        if t.get("unknown_items", "skip") not in ("skip", "allow"):
            raise ValueError("torrent_client unknown_items must be 'skip' or 'allow'.")
        return t

    def validate_paths(self):
        """
        Stop early if a configured directory is missing. Nothing is created here:
        a typo in config.yaml must fail loudly instead of making a new folder.
        """
        missing = []
        dirs = list(self.config.get("unsorted_media_dirs") or [])
        dirs += list((self.config.get("media_dirs") or {}).values())
        for key in [
            "seeding_dir",
            # downloading_dir is not checked: it is never read, and the torrent
            # client creates it on the first download
            "deleted_media_dir",
        ]:
            if self.config.get(key):
                dirs.append(self.config[key])
        for d in dirs:
            if not os.path.isdir(d):
                missing.append(d)
        if missing:
            raise ValueError(
                "Configured directories do not exist (check config.yaml for typos): "
                + ", ".join(sorted(set(missing)))
            )

        # The unfinished-downloads folder must never be a source for sort or clean
        dl = self.downloading_dir
        if dl:
            dl = os.path.realpath(dl)
            sources = list(self.config.get("unsorted_media_dirs") or []) + list(
                (self.config.get("media_dirs") or {}).values()
            )
            for s in sources:
                s = os.path.realpath(s)
                if s == dl or s.startswith(dl + "/") or dl.startswith(s + "/"):
                    raise ValueError(
                        f"downloading_dir {dl} overlaps with media/unsorted dir {s}."
                    )

    @property
    def tmdb_api_key(self):
        if "tmdb_api_key" not in self.config:
            raise ValueError("tmdb_api_key is not set in config.")
        return self.config["tmdb_api_key"]

    @property
    def deleted_media_dir(self):
        if "deleted_media_dir" not in self.config:
            raise ValueError("deleted_media_dir is not set in config.")
        return self.config["deleted_media_dir"]

    # add setter for log_level
    @log_level.setter
    def log_level(self, value):
        self.config["log_level"] = value

    @property
    def dry_run(self):
        if "dry_run" not in self.config:
            return False
        return self.config["dry_run"]

    @dry_run.setter
    def dry_run(self, value):
        self.config["dry_run"] = value

    @property
    def jellyfin(self):
        t = self.config.get("jellyfin", None)
        if not t:
            return None
        if "url" not in t or "api_key" not in t:
            raise ValueError("jellyfin url and api_key are required.")
        return t

    @property
    def radarr(self):
        t = self.config.get("radarr", None)
        if not t:
            return None
        if "url" not in t or "api_key" not in t:
            raise ValueError("radarr url and api_key are required.")
        return t

    @property
    def sonarr(self):
        t = self.config.get("sonarr", None)
        if not t:
            return None
        if "url" not in t or "api_key" not in t:
            raise ValueError("sonarr url and api_key are required.")
        return t

config = Config()
