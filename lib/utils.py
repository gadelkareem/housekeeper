#!/usr/bin/env python3
import logging
import glob
import math
import os
import re
import subprocess
from datetime import datetime

from .logger import Logger

import shutil
import yaml
from .config import config
from pathvalidate import sanitize_filepath
from filelock import FileLock

# NAS / OS housekeeping entries that must never be sorted, cleaned or flattened.
# Matched case-insensitively against every path component.
SYSTEM_DIRS = {"@eadir", "#recycle", "@recycle", "@tmp"}
SYSTEM_FILES = {".ds_store", "thumbs.db"}


class Utils:
    _log = None

    @staticmethod
    def is_system_path(path):
        """True if any part of the path is a NAS/OS system folder or file."""
        parts = [p.lower() for p in str(path).replace("\\", "/").split("/") if p]
        if not parts:
            return False
        return parts[-1] in SYSTEM_FILES or any(p in SYSTEM_DIRS for p in parts)

    @classmethod
    def get_logger(cls):
        if not cls._log or cls._log.level != getattr(logging, config.log_level.upper()):
            cls._log = Logger('utils')
        return cls._log

    @staticmethod
    def get_current_hour():
        return int(datetime.now().strftime('%H'))

    @staticmethod
    def debug(obj, pretty=True, stop_app=True):
        if pretty:
            print(yaml.dump(obj, default_flow_style=False))
        else:
            print(obj)
        if stop_app:
            exit()

    # fix permissions on nas
    @staticmethod
    def fix_permissions(file_path):
        # sudo's PATH often lacks /usr/syno/bin; a missing tool must never
        # look like a failed move or link, so it only logs a warning
        tool = shutil.which("synoacltool") or "/usr/syno/bin/synoacltool"
        if not os.path.exists(tool):
            Utils.get_logger().warning(f"synoacltool not found, permissions not fixed: {file_path}")
            return None
        return subprocess.run([tool, "-enforce-inherit", file_path])

    @classmethod
    def move(cls, src, dst):
        if src == dst:
            cls.get_logger().debug(f"Skipping move: {src} to {dst}")
            return
        if not src or not dst:
            raise ValueError(f"Error: Invalid move: {src} to {dst}")

        # A system path is never a source. #recycle is allowed as a destination
        # because deleted_media_dir may point there on purpose.
        if cls.is_system_path(src) or '@eadir' in str.lower(dst):
            cls.get_logger().warning(f"Skipping move for system files: {src} to {dst}")
            return

        if dst in config.media_dirs.values() or dst == config.deleted_media_dir:
            raise ValueError(f"Destination {dst} is a media directory. Cannot move {src} here.")

        if os.path.exists(dst) and os.path.isfile(dst):
            dst = cls.new_unique_file(os.path.dirname(dst), dst)

        # create missing directories
        if not os.path.exists(os.path.dirname(dst)):
            cls.make_dirs(os.path.dirname(dst))

        cls.get_logger().debug(f"Moving {src} to {dst}")
        if config.dry_run:
            cls.get_logger().debug(f"Dry run: Would move {src} to {dst}")
            return
        try:
            if os.path.isfile(src):
                if shutil.move(src, dst):
                    cls.get_logger().info(f"Moved {src} to {dst}")
                    if os.path.exists(src):
                        # delete file
                        shutil.rmtree(src, ignore_errors=True)
                else:
                    cls.get_logger().error(f"Error moving {src} to {dst}")
            elif os.path.isdir(src):
                for f in os.listdir(src):
                    cls.move(os.path.join(src, f), os.path.join(dst, f))
                if os.path.exists(src) and not os.path.exists(dst):
                    try:
                        shutil.move(src, dst)
                    except:
                        pass
                if os.path.exists(src):
                    shutil.rmtree(src, ignore_errors=True)

            if os.path.exists(dst):
                if config.fix_nas_permissions:
                    cls.get_logger().debug(f"Fixing permissions for {dst}")
                    cls.fix_permissions(dst)

        except Exception as e:
            cls.get_logger().error(f"Error moving {src} to {dst}. Error: " + repr(e))

    @staticmethod
    def is_big_file(file):
        return os.path.isfile(file) and os.path.getsize(file) > config.hd_media_file_size

    @staticmethod
    def is_video_file(filepath):
        return os.path.isfile(filepath) and str.lower(filepath).endswith(
            ('.mkv', '.mp4', '.avi', '.mov', '.wmv', '.mpg', '.mp2', '.mpeg', '.mpe', '.mpv', '.m2v', '.m4v', '.ts'))

    @classmethod
    def make_dirs(cls, d):
        cls.get_logger().debug(f"Creating directory: {d}")
        try:
            if not os.path.exists(d) and not config.dry_run:
                return os.makedirs(d, exist_ok=True)
        except Exception as e:
            cls.get_logger().error(f"Error creating directory: {d}", repr(e))
            return False
        return True

    @staticmethod
    def clean_path(s):
        s = s.strip()
        s = re.sub(r'^(\[.*?\]|www\.[^\.]+\.[^\.]+)', '', s, flags=re.IGNORECASE)
        s = re.sub(r'[:\\]+', '', s, flags=re.IGNORECASE)
        return sanitize_filepath(s)

    @staticmethod
    def size(p, human_readable=True):
        s = 0
        if os.path.isfile(p):
            s = os.path.getsize(p)
        else:
            s = sum(os.path.getsize(f) for f in glob.iglob(glob.escape(p) + '/**', recursive=True) if os.path.isfile(f))
        return Utils.convert_size(s) if human_readable else s

    @staticmethod
    def new_unique_file(dir, file):
        if os.path.isfile(file):
            unique_filename = os.path.basename(file)
        else:
            unique_filename = os.path.dirname(file)

        count = 1
        while os.path.exists(os.path.join(dir, unique_filename)):
            name, ext = os.path.splitext(unique_filename)
            name = re.sub(r'[_\d]+$', '', name)
            unique_filename = f"{name}_{count}{ext}"
            count += 1

        return os.path.join(dir, unique_filename)

    @classmethod
    def extras_dir(cls, media_path):
        e = os.path.join(media_path, "extras")
        cls.make_dirs(e)  # dry-run aware
        return e

    @classmethod
    def trailers_dir(cls, file_path):
        e = os.path.join(file_path, "trailers")
        cls.make_dirs(e)  # dry-run aware
        return e

    @staticmethod
    def media_dir(file_path):
        for d in config.media_dirs.values():
            if file_path.startswith(d):
                return os.path.join(d, file_path.replace(d, "").split("/")[1])
        return None

    @classmethod
    def delete(cls, p):
        cls.get_logger().info(f"Deleting {p}")
        if config.dry_run:
            cls.get_logger().debug(f"Dry run: Would delete {p}")
            return
        try:
            cls.move(p, cls.replace_media_path(p, config.deleted_media_dir))
        except Exception as e:
            cls.get_logger().error(f"Error deleting {p}. Error: " + repr(e))

    @staticmethod
    def replace_media_path(p, new_path):
        for d in config.media_dirs.values():
            if p.startswith(d):
                return p.replace(d, new_path)
        return None

    @staticmethod
    def convert_size(size_bytes):
        if size_bytes == 0:
            return "0B"
        size_name = ("B", "KB", "MB", "GB", "TB", "PB", "EB", "ZB", "YB")
        i = int(math.floor(math.log(size_bytes, 1024)))
        p = math.pow(1024, i)
        s = round(size_bytes / p, 2)
        return "%s %s" % (s, size_name[i])

    @classmethod
    def listdir(cls, d):
        for f in os.scandir(d):
            if not os.path.exists(f.path) or cls.is_system_path(f.path):
                continue
            yield f.name

    @classmethod
    def walk_files(cls, d):
        """Recursive listing like glob('**') that never enters system folders."""
        yield d
        for root, dirs, files in os.walk(d):
            dirs[:] = sorted(x for x in dirs if not cls.is_system_path(os.path.join(root, x)))
            for x in dirs:
                yield os.path.join(root, x)
            for x in sorted(files):
                p = os.path.join(root, x)
                if not cls.is_system_path(p):
                    yield p

    @classmethod
    def link(cls, src, dst):
        """
        Hardlink a file into the library so the torrent keeps seeding the original.
        Never copies or moves: if a hardlink is impossible the file is left alone.
        Returns True when dst ends up being the same file as src.
        """
        if not src or not dst:
            raise ValueError(f"Error: Invalid link: {src} to {dst}")
        if cls.is_system_path(src) or not os.path.isfile(src):
            cls.get_logger().debug(f"Skipping link (not a regular file): {src}")
            return False
        if os.path.exists(dst):
            if os.path.samefile(src, dst):
                cls.get_logger().debug(f"Already linked: {dst}")
                return True
            dst = cls.new_unique_file(os.path.dirname(dst), dst)
        cls.get_logger().debug(f"Linking {src} to {dst}")
        if config.dry_run:
            cls.get_logger().info(f"Dry run: Would link {src} to {dst}")
            return False
        cls.make_dirs(os.path.dirname(dst))
        try:
            os.link(src, dst)
        except OSError as e:
            # EXDEV (other volume) or EPERM: leave the file seeding, do not copy
            cls.get_logger().error(f"Cannot hardlink {src} to {dst}: {e!r}")
            return False
        cls.get_logger().info(f"Linked {src} to {dst}")
        if config.fix_nas_permissions:
            cls.fix_permissions(dst)
        return True

    @classmethod
    def merge_directory(cls, src_path, dst_path):
        """
        Merge contents of src_path into dst_path, keeping newer files.
        Args:
            src_path: Source directory path
            dst_path: Destination directory path
        """
        src_name = os.path.basename(src_path)
        dst_name = os.path.basename(dst_path)
        
        cls.get_logger().debug(f"Processing contents of '{src_name}' to merge into '{dst_name}'")
        
        for item in cls.listdir(src_path):
            src_item = os.path.join(src_path, item)
            dst_item = os.path.join(dst_path, item)
            
            if os.path.exists(dst_item):
                if os.path.isdir(src_item):
                    cls.get_logger().debug(f"Merging directory: {item}")
                    for sub_item in cls.listdir(src_item):
                        src_sub = os.path.join(src_item, sub_item)
                        dst_sub = os.path.join(dst_item, sub_item)
                        if not os.path.exists(dst_sub):
                            cls.get_logger().debug(f"Moving new file: {sub_item}")
                            cls.move(src_sub, dst_sub)
                        elif os.path.getmtime(src_sub) > os.path.getmtime(dst_sub):
                            cls.get_logger().debug(f"Updating newer file: {sub_item}")
                            cls.move(src_sub, dst_sub)
                else:
                    if os.path.getmtime(src_item) > os.path.getmtime(dst_item):
                        cls.get_logger().debug(f"Updating newer file: {item}")
                        cls.move(src_item, dst_item)
            else:
                cls.get_logger().debug(f"Moving new item: {item}")
                cls.move(src_item, dst_item)
        
        cls.get_logger().debug(f"Deleting source directory: {src_name}")
        cls.delete(src_path)


    @classmethod
    def get_app_lock(cls):
        """Get a filelock instance for application locking"""
        lock_file = '/tmp/housekeeper.lock'
        return FileLock(lock_file, timeout=1)  # 1 second timeout
