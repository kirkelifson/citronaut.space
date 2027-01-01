"""Refresh the container's persisted baseball archive once a day during the season."""
from datetime import datetime
from pathlib import Path
import shutil
import subprocess
import sys
from time import sleep

import sync_baseball

CACHE = Path('/state/baseball-games.json')
SEED = Path(__file__).with_name('baseball-games.seed.json')
SOURCES = Path('/state/sources')


def main():
    if not CACHE.exists():
        CACHE.write_bytes(SEED.read_bytes())
    while True:
        today = datetime.now(sync_baseball.ORLANDO).date()
        # Knights baseball and softball both run February through June; the
        # worker makes no upstream requests outside that window. The raw
        # source cache is per day: fetch() trusts cached files, so reusing one
        # across days would pin the schedule and never refresh scores.
        if 2 <= today.month <= 6:
            sources = SOURCES / today.isoformat()
            try:
                sync_baseball.main(['--from-year', str(today.year), '--through-year', str(today.year),
                                    '--cache-dir', str(sources), '--output', str(CACHE)])
                for stale in SOURCES.iterdir():
                    if stale.name != today.isoformat():
                        shutil.rmtree(stale, ignore_errors=True)
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                print(f'Baseball sync failed: {error}; retrying in 24 hours.', file=sys.stderr)
            except SystemExit:
                # argparse already reported the details; treat as a failed day.
                print('Baseball sync failed; retrying in 24 hours.', file=sys.stderr)
        sleep(86400)


if __name__ == '__main__':
    main()
