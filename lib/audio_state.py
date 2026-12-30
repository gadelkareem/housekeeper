"""Record of audio-checked files, so each file is probed once.

A file counts as done while its size and modification time are unchanged;
a new download or an edit by anything else changes them and the file is checked again."""
import os
import sqlite3
import threading
import time

ERROR_RETRY_SECONDS = 24 * 3600  # a file that failed is tried again after a day


class AudioState:
    def __init__(self, path: str):
        self.path = path
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS files (path TEXT PRIMARY KEY, size INTEGER, "
            "mtime_ns INTEGER, result TEXT, checked_at REAL)"
        )
        self._db.commit()

    def is_done(self, path: str, st: os.stat_result) -> bool:
        with self._lock:
            row = self._db.execute(
                "SELECT size, mtime_ns, result, checked_at FROM files WHERE path=?", (path,)
            ).fetchone()
        if not row or row[0] != st.st_size or row[1] != st.st_mtime_ns:
            return False
        if row[2] == "error":
            return time.time() - row[3] < ERROR_RETRY_SECONDS
        return True

    def mark(self, path: str, st: os.stat_result, result: str) -> None:
        """result: ok (nothing to do), fixed, error."""
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO files VALUES (?,?,?,?,?)",
                (path, st.st_size, st.st_mtime_ns, result, time.time()),
            )
            self._db.commit()

    def prune(self) -> int:
        """Forget files that no longer exist."""
        with self._lock:
            paths = [r[0] for r in self._db.execute("SELECT path FROM files")]
            gone = [(p,) for p in paths if not os.path.exists(p)]
            self._db.executemany("DELETE FROM files WHERE path=?", gone)
            self._db.commit()
        return len(gone)

    def close(self) -> None:
        with self._lock:
            self._db.close()
