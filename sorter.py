import os

from lib.cache import cache
from lib.classifier import Classifier
from lib.config import config
from lib.logger import Logger
from lib.threaded import Threaded
from lib.torrent_client import TorrentClient
from lib.utils import Utils


def linked_key(path):
    # Identifies a seeding file already linked into the library, even after the
    # library copy was later renamed, upgraded or deleted.
    st = os.stat(path)
    return f"linked:{st.st_dev}:{st.st_ino}"


def is_inside(path, parent):
    if not parent:
        return False
    path, parent = os.path.realpath(path), os.path.realpath(parent)
    return path == parent or path.startswith(parent.rstrip("/") + "/")


class Sorter:
    def __init__(self, unsorted_media_dirs):
        self.unsorted_media_dirs = unsorted_media_dirs
        self.log = Logger(__name__)
        self.threaded = Threaded(5)
        self._client = None

    def torrent_client(self):
        # Loaded once per run, only when a seeding folder is about to be read
        if self._client is None:
            self._client = TorrentClient()
            self._client.load()
        return self._client

    def sort(self):
        for media_dir in self.unsorted_media_dirs:
            if is_inside(media_dir, config.downloading_dir):
                self.log.error(f"Refusing to sort the unfinished-downloads folder: {media_dir}")
                continue

            seeding = is_inside(media_dir, config.seeding_dir)
            if seeding and not self.torrent_client().loaded:
                # Fail closed: without the client we cannot tell finished from unfinished
                self.log.error(f"SKIPPING {media_dir}: torrent client not reachable, cannot check downloads.")
                continue

            for filepath in Utils.walk_files(media_dir):
                if not (os.path.exists(filepath) and Utils.is_video_file(filepath) and Utils.is_big_file(filepath)):
                    self.log.debug(f"Ignoring: {filepath}")
                    continue
                if is_inside(filepath, config.downloading_dir):
                    continue

                if seeding:
                    if not self.torrent_client().is_safe(filepath):
                        self.log.info(f"Skipping (unfinished or unknown torrent): {filepath}")
                        continue
                    if os.stat(filepath).st_nlink > 1 or cache.get(linked_key(filepath)):
                        self.log.debug(f"Already in library: {filepath}")
                        continue

                self.log.info(f"Sorting{' (hardlink)' if seeding else ''}: {filepath}")
                classifier = Classifier(filepath)
                self.threaded.run(classifier.classify_move, link=seeding)

        self.threaded.wait()

        self.log.info(f"Done")
