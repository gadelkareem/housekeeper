#!/usr/bin/env python3
"""
Housekeeping script for media libraries

Usage:
    ./cli.py [--debug] [--dry-run] sort|clean|repair-seeding|fix-audio
"""
import click
from filelock import Timeout

from cleaner import Cleaner
from lib.config import config
from lib.utils import Utils
from lib.audio_manager import AudioManager
from sorter import Sorter

@click.group()
@click.option("--debug/--no-debug", default=False, is_flag=True)
@click.option("--dry-run", default=False, is_flag=True)
@click.pass_context
def cli(ctx, debug=False, dry_run=False):
    """Media Manager CLI"""
    if debug:
        click.echo("Debug mode is enabled")
        config.log_level = "DEBUG"
    if dry_run:
        click.echo("Dry run is enabled")
        config.dry_run = True
    # Stop before touching anything if a configured folder is missing (typos)
    try:
        config.validate_paths()
    except ValueError as e:
        raise click.ClickException(str(e))
    ctx.call_on_close(_on_close)


def _dry_run_option(f):
    # Same as the global --dry-run, also accepted after the command name
    def enable(ctx, param, value):
        if value:
            click.echo("Dry run is enabled")
            config.dry_run = True
        return value

    return click.option(
        "--dry-run", "dry_run_cmd", is_flag=True, default=False,
        expose_value=False, callback=enable, help="Log changes without making them.",
    )(f)


def _on_close():
    # This function will be called after every command execution
    click.echo("Closing...")


@cli.command()
@_dry_run_option
def sort():
    """Sort media files."""
    Sorter(config.unsorted_media_dirs).sort()


@cli.command()
@_dry_run_option
def clean():
    """Delete empty media directories and low quality media files."""
    cleaner = Cleaner(config.media_dirs.values())
    for d in cleaner.skipped_dirs:
        click.echo(f"Not cleaning torrent folder (left to the torrent client): {d}")
    cleaner.flatten_media_dirs()
    cleaner.clean()
    cleaner = Cleaner(config.final_media_dirs)
    cleaner.unmonitor()
    cleaner.move_trailers()
    # run only between 8am and 10am
    if 7 <= Utils.get_current_hour() <= 10:
        cleaner.merge_case_duplicates() 
        cleaner.delete_low_quality()
    cleaner.fix_jellyfin_nfo()
    
    cleaner.clean()


@cli.command("repair-seeding")
@_dry_run_option
@click.option("--apply", is_flag=True, default=False, help="Make the changes (default: only list them).")
def repair_seeding(apply):
    """Put torrent files moved into the library back into the seeding folder."""
    from lib.repair import SeedingRepair
    SeedingRepair(apply=apply).run()


@cli.command()
def fix_audio():
    """Fix audio tracks to set English as default when available."""
    audio_manager = AudioManager(config.final_media_dirs)
    audio_manager.scan_and_fix_audio_tracks()


cli.add_command(sort)
cli.add_command(clean)
cli.add_command(fix_audio)
cli.add_command(repair_seeding)

if __name__ == "__main__":
    try:
        # Use the file lock library to handle locking
        with Utils.get_app_lock():
            cli()
    except Timeout:
        click.echo("Error: Another instance is already running.")
        exit(1)
