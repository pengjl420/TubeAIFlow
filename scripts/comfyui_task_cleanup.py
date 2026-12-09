"""Remove expired TubeAiFolw task files from the cloud ComfyUI host."""

import argparse
import os
import re
import stat
import time
from datetime import datetime
from pathlib import Path


HOUR = 3600
VISUAL = Path('/root/ComfyUI')
NARRATION = Path('/root/tubeaifolw-narration/state')
TASK_ID = r'(?:[0-9a-z]{10}|[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})'
IMAGE_INPUT = re.compile(rf'tubeaifolw_{TASK_ID}(?:_[0-9]+)?\.[A-Za-z0-9]+')
NARRATION_INPUT = re.compile(rf'tubeaifolw-(?:narration|batch)-{TASK_ID}(?:-[0-9]+)?\.[A-Za-z0-9]+')
LOCATIONS = (
    (VISUAL / 'output/TubeAiFolw', None),
    (VISUAL / 'temp/TubeAiFolw', None),
    (VISUAL / 'input', IMAGE_INPUT),
    (NARRATION / 'output/TubeAiFolwNarration', None),
    (NARRATION / 'temp/TubeAiFolwNarration', None),
    (NARRATION / 'input', NARRATION_INPUT),
)


def cleanup(*, dry_run):
    cutoff = time.time() - 24 * HOUR
    errors = 0

    def report_error(error):
        nonlocal errors
        errors += 1
        print(error, flush=True)

    print(f'{datetime.now().astimezone().isoformat()} {"preview" if dry_run else "cleanup"}', flush=True)
    for root, pattern in LOCATIONS:
        try:
            if root.resolve() != root:
                raise OSError(f'Skipping redirected path: {root}')
            if not stat.S_ISDIR(root.stat().st_mode):
                raise OSError(f'Expected a directory: {root}')
        except FileNotFoundError:
            continue
        except OSError as error:
            report_error(error)
            continue

        count = size = 0
        for _, directories, names, fd in os.fwalk(root, follow_symlinks=False, onerror=report_error):
            if pattern is not None:
                directories.clear()
            for name in names:
                if pattern is not None and not pattern.fullmatch(name):
                    continue
                try:
                    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                    if not stat.S_ISREG(info.st_mode) or info.st_mtime >= cutoff:
                        continue
                    if not dry_run:
                        os.unlink(name, dir_fd=fd)
                except FileNotFoundError:
                    continue
                except OSError as error:
                    report_error(error)
                    continue
                count += 1
                size += info.st_size
        print(f'{root}: {count} files, {size} bytes', flush=True)
    return bool(errors)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--hourly', action='store_true')
    mode.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    if not args.hourly:
        return cleanup(dry_run=args.dry_run)

    while True:
        now = time.time()
        next_run = (int(now) // HOUR + 1) * HOUR
        print(f'Next cleanup: {datetime.fromtimestamp(next_run).astimezone().isoformat()}', flush=True)
        time.sleep(next_run - now)
        cleanup(dry_run=False)


if __name__ == '__main__':
    raise SystemExit(main())
