"""
Put torrent files back where the torrent client expects them.

Older versions moved files out of the seeding folder into the library, which
left torrents with nothing to seed, and sometimes moved half-downloaded files.
For every torrent file missing on disk this finds the library copy and:
- finished torrent: hardlinks the library file back (same file, no extra space),
  only when the size matches exactly;
- unfinished torrent: moves the partial library file back so the download can
  finish there (housekeeper links it into the library again once complete).

Dry run unless apply=True. Run it on the machine that holds the files
(hardlinks do not work over SMB).
"""
import os
from collections import defaultdict

from .config import config
from .logger import Logger
from .torrent_client import TorrentClient
from .utils import Utils


def _key(name):
    # Library names went through Utils.clean_path; compare both forms
    return Utils.clean_path(name).lower()


class SeedingRepair:
    def __init__(self, apply=False):
        self.apply = apply and not config.dry_run
        self.log = Logger(__name__)
        self.client = TorrentClient()
        self.index = defaultdict(list)  # name key -> [paths]
        self.stats = defaultdict(int)

    def build_index(self):
        # Every library folder (unsorted included), never the torrent folders
        torrent_dirs = [os.path.realpath(x) for x in (config.seeding_dir, config.downloading_dir) if x]
        dirs = [d for d in config.media_dirs.values() if os.path.realpath(d) not in torrent_dirs]
        # Copies removed as duplicates may still be in the recycle folder
        if config.config.get("deleted_media_dir"):
            dirs.append(config.deleted_media_dir)
        for d in dirs:
            if not os.path.isdir(d):
                continue
            # The recycle folder is a system folder: walk it on purpose here
            for root, _, files in os.walk(d):
                if "@eadir" in root.lower():
                    continue
                for f in files:
                    p = os.path.join(root, f)
                    self.index[f.lower()].append(p)
                    self.index[_key(f)].append(p)
        self.log.info(f"Indexed library: {len(self.index)} names.")

    def candidates(self, name, size, exact_size):
        seen, out = set(), []
        for p in self.index.get(name.lower(), []) + self.index.get(_key(name), []):
            if p in seen or not os.path.isfile(p):
                continue
            seen.add(p)
            if exact_size and os.path.getsize(p) != size:
                continue
            out.append(p)
        return out

    def run(self):
        if not self.client.load():
            self.log.error("Torrent client not usable: nothing repaired.")
            return False
        self.build_index()
        for t in self.client.torrents:
            try:
                files = self.client.files(t["hash"])
            except Exception as e:
                self.log.error(f"Cannot list files of {t.get('name')}: {e!r}")
                self.stats["errors"] += 1
                continue
            for f in files:
                # Judge each file, not the whole torrent: in a half-done season
                # pack the finished episodes stay in the library (linked back)
                complete = (f.get("progress") or 0) >= 1
                expected = self.client._local_path(os.path.join(t["save_path"], f["name"]))
                # Names come from the torrent: never follow one out of its folder
                base = self.client._local_path(t["save_path"])
                if not expected.startswith(base + "/"):
                    self.stats["errors"] += 1
                    self.log.error(f"Unsafe path in torrent, skipped: {f['name']}")
                    continue
                if os.path.exists(expected):
                    self.stats["present"] += 1
                    continue
                name = os.path.basename(f["name"])
                # Partial files also keep the full size when the client writes
                # sparse files. A different size can be another release or a
                # download still being written: check the client again first
                found = self.candidates(name, f.get("size"), exact_size=True)
                if not found and not complete:
                    found = self.candidates(name, f.get("size"), exact_size=False)
                    if found:
                        self.stats["unfinished, size differs (check by hand)"] += 1
                        self.log.warning(f"CHECK BY HAND, size differs: {found[0]} for {f['name']}")
                        continue
                if not found:
                    self.stats["not found"] += 1
                    self.log.warning(f"NOT FOUND ({'done' if complete else 'unfinished'}): {f['name']}")
                    continue
                src = found[0]
                if complete:
                    self._link(src, expected)
                else:
                    self._move_back(src, expected)
        for k, v in sorted(self.stats.items()):
            self.log.info(f"{k}: {v}")
        if not self.apply:
            self.log.info("Dry run: nothing changed. Use --apply to repair.")
        return True

    def _link(self, src, dst):
        self.stats["link back (finished)"] += 1
        self.log.info(f"LINK back: {src} -> {dst}")
        if not self.apply:
            return
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        try:
            os.link(src, dst)
        except OSError as e:
            self.stats["errors"] += 1
            self.log.error(f"Link failed {src} -> {dst}: {e!r}")
            return
        if config.fix_nas_permissions:
            Utils.fix_permissions(dst)

    def _move_back(self, src, dst):
        self.stats["move back (unfinished)"] += 1
        self.log.info(f"MOVE back partial: {src} -> {dst}")
        if not self.apply:
            return
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        try:
            # Same volume: a rename keeps the file the client may still have open
            os.rename(src, dst)
        except OSError as e:
            self.stats["errors"] += 1
            self.log.error(f"Move failed {src} -> {dst}: {e!r}")
