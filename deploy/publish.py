#!/usr/bin/env python3
"""Build or publish a public-only replay from an existing parking JSON export."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory


VISUALIZATION = Path(__file__).resolve().parents[1] / 'visualization'
SPORTS = ('football-games.json', 'basketball-games.json', 'baseball-games.json')
DAY = 24 * 60 * 60
MONTH_ID = re.compile(r'[0-9]{4}-(?:0[1-9]|1[0-2])')
ASSET_REF = re.compile(r'\b(src|href)="((?:vendor/)?[a-zA-Z0-9_.-]+\.(?:js|css))(?:\?v=[0-9]+)?"')


def read_regular(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f'{path}: expected a regular file, not a symlink')
    return path.read_bytes()


def parse_json(raw, path):
    try:
        return json.loads(raw)
    except (ValueError, UnicodeError) as error:
        raise ValueError(f'{path}: {error}') from error


def write_asset(out, path, raw):
    url = f'assets/{path.stem}.{sha256(raw).hexdigest()}{path.suffix}'
    (out / url).write_bytes(raw)
    return url


def check_coverage(index, actual, path):
    def coverage_days(rows):
        if not isinstance(rows, list):
            raise ValueError(f'{path}: missing or invalid day coverage')
        days = {}
        for row in rows:
            if (not isinstance(row, list) or len(row) != 2 or type(row[0]) is not int
                    or type(row[1]) is not int or row[0] in days
                    or not 0 < row[1] <= actual.get(row[0], 0)):
                raise ValueError(f'{path}: invalid day coverage entry: {row!r}')
            days[row[0]] = row[1]
        return days

    if coverage_days(index.get('days')) != actual:
        raise ValueError(f'{path}: day coverage does not match the monthly frames; re-export and retry')
    for field in ('campusDays', 'garageDays'):
        groups = index.get(field)
        if groups is not None:
            if not isinstance(groups, dict):
                raise ValueError(f'{path}: {field} must map names to day coverage')
            for rows in groups.values():
                coverage_days(rows)


def package_parking(data, out):
    path = data / 'index.json'
    index = parse_json(read_regular(path), path)
    months = index.get('months') if isinstance(index, dict) else None
    garages = index.get('garages') if isinstance(index, dict) else None
    if not isinstance(months, list) or not months or not isinstance(garages, list) or not garages:
        raise ValueError(f'{path}: expected a nonempty parking export with months and garages')

    previous = ''
    actual_days = Counter()
    for record in months:
        name = record.get('id') if isinstance(record, dict) else None
        if not isinstance(name, str) or not MONTH_ID.fullmatch(name) or name <= previous:
            raise ValueError(f'{path}: invalid, duplicated or unordered month id: {name!r}')
        previous = name
        month_path = data / f'{name}.json'
        raw = read_regular(month_path)
        frames = parse_json(raw, month_path)
        if (not isinstance(frames, list) or not frames or len(frames) != record.get('frames')
                or any(not isinstance(frame, list) or len(frame) != len(garages) + 1
                       or type(frame[0]) is not int for frame in frames)
                or any(a[0] >= b[0] for a, b in zip(frames, frames[1:]))
                or (frames[0][0], frames[-1][0]) != (record.get('first'), record.get('last'))):
            raise ValueError(f'{month_path}: frames do not match the parking index; re-export and retry')
        actual_days.update(stamp - stamp % DAY for stamp, *_ in frames)
        record['url'] = write_asset(out, month_path, raw)
    check_coverage(index, actual_days, path)
    (out / 'data/index.json').write_text(json.dumps(index, separators=(',', ':')) + '\n', encoding='utf-8')


def build(data, out):
    if out.is_symlink() or (out.exists() and (not out.is_dir() or any(out.iterdir()))):
        raise ValueError(f'{out}: output must be a new or empty directory')
    (out / 'assets').mkdir(parents=True)
    (out / 'data').mkdir()
    package_parking(data, out)
    for name in SPORTS:
        path = data / name
        if not path.exists() and not path.is_symlink():
            path = VISUALIZATION / name
        raw = read_regular(path)
        archive = parse_json(raw, path)
        if not isinstance(archive, dict) or not isinstance(archive.get('seasons'), dict) or not archive['seasons']:
            raise ValueError(f'{path}: expected a sports archive with seasons')
        (out / 'data' / name).write_bytes(raw)

    def rewrite(match):
        path = VISUALIZATION / match[2]
        return f'{match[1]}="{write_asset(out, path, read_regular(path))}"'

    html_path = VISUALIZATION / 'index.html'
    license_path = VISUALIZATION / 'vendor/three.LICENSE'
    if license_path.parent.is_symlink():
        raise ValueError(f'{license_path.parent}: expected a regular vendor directory')
    write_asset(out, license_path, read_regular(license_path))
    html = ASSET_REF.sub(rewrite, read_regular(html_path).decode('utf-8'))
    (out / 'index.html').write_text(html, encoding='utf-8')


def publish(out, bucket):
    s3 = f's3://{bucket}/'
    aws = ['aws', 's3']
    options = ['--region', 'us-east-1', '--no-follow-symlinks', '--only-show-errors']
    # Existing pages and manifests can keep referring to old immutable keys.
    subprocess.run([*aws, 'sync', str(out / 'assets'), f'{s3}assets/', *options, '--size-only',
                    '--cache-control', 'public,max-age=31536000,immutable'], check=True)
    for key in (*(f'data/{name}' for name in SPORTS), 'data/index.json', 'index.html'):
        content_type = 'text/html; charset=utf-8' if key.endswith('.html') else 'application/json'
        subprocess.run([*aws, 'cp', str(out / key), f'{s3}{key}', *options, '--content-type', content_type,
                        '--cache-control', 'public,max-age=0,s-maxage=60'], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data', type=Path, default=VISUALIZATION / 'data', help='existing parking export directory')
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument('--output', type=Path, help='new or empty directory for a local build')
    target.add_argument('--bucket', help='name of the AWS stack’s BucketName output')
    args = parser.parse_args()
    if args.bucket is not None and not re.fullmatch(r'[a-z0-9][a-z0-9-]{1,61}[a-z0-9]', args.bucket):
        parser.error('--bucket expects the stack bucket name, not an S3 URI or prefix')
    try:
        if args.output is not None:
            build(args.data, args.output)
            print(f'Built public replay in {args.output}')
        else:
            with TemporaryDirectory(prefix='citronaut-publish-') as temp:
                out = Path(temp)
                build(args.data, out)
                publish(out, args.bucket)
            print(f'Published public replay to s3://{args.bucket}/')
    except subprocess.CalledProcessError as error:
        parser.exit(1, f'AWS S3 {error.cmd[2]} to {error.cmd[4]} failed with status {error.returncode}; '
                       'see AWS CLI output\n')
    except (OSError, ValueError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()
