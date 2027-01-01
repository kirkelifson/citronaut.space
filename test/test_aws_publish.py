"""Exercise the deploy CLI without reading or writing the real archive."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


ROOT = Path(__file__).resolve().parents[1]
PUBLISH = ROOT / 'deploy/publish.py'
STAMP = 1704067200


class BuildTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.data = self.root / 'export'
        self.data.mkdir()
        self.record = {'id': '2024-01', 'first': STAMP, 'last': STAMP, 'frames': 1}
        self.index = {'garages': ['A'], 'months': [self.record], 'days': [[STAMP, 1]]}
        self.month = self.data / '2024-01.json'
        self.month.write_text(json.dumps([[STAMP, [2, 10, None, None]]]))
        self.index_path = self.data / 'index.json'
        self.index_path.write_text(json.dumps(self.index))
        self.out = self.root / 'public'

    def run_cli(self, *args, **options):
        return subprocess.run([sys.executable, str(PUBLISH), '--data', str(self.data), *args],
                              cwd=self.root, capture_output=True, text=True, **options)

    def build(self, out):
        result = self.run_cli('--output', str(out))
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads((out / 'data/index.json').read_text())['months'][0]['url']

    def test_build_contains_only_page_dependencies_and_public_data(self):
        for name in ('parking.sqlite', '.env', '1999-01.json'):
            (self.data / name).write_text('not public')
        current = {'seasons': {'2026': []}}
        (self.data / 'football-games.json').write_text(json.dumps(current))
        month_url = self.build(self.out)
        alternate_url = self.build(self.root / 'repeat')
        self.assertEqual(month_url, alternate_url)
        self.assertEqual((self.out / month_url).read_bytes(), self.month.read_bytes())
        self.assertEqual(json.loads(self.index_path.read_text()), self.index)

        html = (self.out / 'index.html').read_text()
        urls = re.findall(r'(?:src|href)="(assets/[^\"]+)"', html)
        source = (ROOT / 'visualization/index.html').read_text()
        originals = re.findall(r'(?:src|href)="([^\"]+\.(?:css|js))\?v=\d+"', source)
        self.assertEqual(len(urls), len(originals))
        self.assertGreater(len(urls), 0)
        for path, original in zip(urls, originals):
            self.assertEqual((self.out / path).read_bytes(), (ROOT / 'visualization' / original).read_bytes())
        self.assertNotIn('?v=', html)
        licenses = list((self.out / 'assets').glob('three.*.LICENSE'))
        self.assertEqual(len(licenses), 1)
        self.assertEqual(licenses[0].read_bytes(), (ROOT / 'visualization/vendor/three.LICENSE').read_bytes())
        sports = ['football-games.json', 'basketball-games.json', 'baseball-games.json']
        self.assertEqual(json.loads((self.out / 'data' / sports[0]).read_text()), current)
        for key in sports[1:]:
            self.assertEqual((self.out / 'data' / key).read_bytes(), (ROOT / 'visualization' / key).read_bytes())
        self.assertEqual({p.relative_to(self.out).as_posix() for p in self.out.rglob('*') if p.is_file()},
                         {'index.html', 'data/index.json', month_url, *urls,
                          *(f'data/{key}' for key in sports), f'assets/{licenses[0].name}'})

    def test_changed_month_has_a_new_url_even_at_the_same_size(self):
        before = self.build(self.out)
        self.month.write_bytes(self.month.read_bytes().replace(b'[2,', b'[3,'))
        after = self.build(self.root / 'next-release')
        self.assertNotEqual(before, after)
        self.assertEqual((self.out / before).read_bytes().count(b'[2,'), 1)

    def test_refuses_missing_mismatched_or_unsafe_months(self):
        for payload, error in [(None, '2024-01.json'), ('[]', '2024-01'), ('unsafe', 'month id')]:
            with self.subTest(payload=payload):
                if payload is None:
                    self.month.unlink()
                elif payload == 'unsafe':
                    self.record['id'] = '../parking'
                    self.index_path.write_text(json.dumps(self.index))
                else:
                    self.month.write_text(payload)
                result = self.run_cli('--output', str(self.root / str(payload)))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(error, result.stderr)

    def test_refuses_a_symlink_instead_of_a_month(self):
        private = self.root / 'private.json'
        self.month.rename(private)
        self.month.symlink_to(private)
        result = self.run_cli('--output', str(self.out))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('2024-01.json', result.stderr)

    def test_refuses_to_write_into_a_nonempty_directory(self):
        result = self.run_cli('--output', str(self.data))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('empty', result.stderr)
        self.assertEqual(json.loads(self.index_path.read_text()), self.index)

    def publish(self, *, fail_at=''):
        commands = self.root / 'aws-commands'
        commands.unlink(missing_ok=True)
        aws = self.root / 'aws'
        aws.write_text(
            '#!/bin/sh\nprintf "%s\\t" "$@" >> "$CALLS"\nprintf "\\n" >> "$CALLS"\n'
            'case "$4" in *"/$FAIL_AT") exit 1 ;; esac\nexit 0\n'
        )
        aws.chmod(0o755)
        env = dict(os.environ, PATH=f'{self.root}{os.pathsep}{os.environ["PATH"]}',
                   CALLS=str(commands), FAIL_AT=fail_at or 'never-matches')
        result = self.run_cli('--bucket', 'replay-test-bucket', env=env)
        calls = [line.rstrip('\t').split('\t') for line in commands.read_text().splitlines()] if commands.exists() else []
        return result, calls

    def test_publish_uploads_immutable_assets_before_the_mutable_indexes(self):
        result, calls = self.publish()
        self.assertEqual(result.returncode, 0, result.stderr)
        target = 's3://replay-test-bucket/'
        self.assertEqual([call[3] for call in calls], [
            f'{target}assets/', f'{target}data/football-games.json', f'{target}data/basketball-games.json',
            f'{target}data/baseball-games.json', f'{target}data/index.json', f'{target}index.html',
        ])
        self.assertEqual(calls[0][:2], ['s3', 'sync'])
        self.assertIn('--size-only', calls[0])
        self.assertIn('public,max-age=31536000,immutable', calls[0])
        self.assertTrue(all(call[:2] == ['s3', 'cp'] for call in calls[1:]))
        self.assertTrue(all('public,max-age=0,s-maxage=60' in call for call in calls[1:]))
        self.assertIn('text/html; charset=utf-8', calls[-1])
        self.assertTrue(all('--delete' not in call for call in calls))

    def test_publish_does_not_upload_indexes_when_the_asset_upload_fails(self):
        result, calls = self.publish(fail_at='assets/')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual([call[1] for call in calls], ['sync'])

    def test_publish_stops_and_names_failed_manifest_after_sports_uploads(self):
        result, calls = self.publish(fail_at='data/index.json')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual([call[3].split('/', 3)[-1] for call in calls], [
            'assets/', 'data/football-games.json', 'data/basketball-games.json',
            'data/baseball-games.json', 'data/index.json',
        ])
        self.assertIn('s3://replay-test-bucket/data/index.json', result.stderr)

    def test_publish_rejects_bad_day_coverage_before_calling_aws(self):
        for changes in ({'days': None}, {'days': [STAMP]}, {'days': [[STAMP, 2]]},
                        {'campusDays': {'main': {'invalid': 1}}}, {'garageDays': {'A': [STAMP]}}):
            with self.subTest(changes=changes):
                self.index_path.write_text(json.dumps(self.index | changes))
                result, calls = self.publish()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('day coverage', result.stderr)
                self.assertEqual(calls, [])

    def test_publish_does_not_call_aws_when_the_archive_is_incomplete(self):
        self.month.unlink()
        result, calls = self.publish()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('2024-01.json', result.stderr)
        self.assertEqual(calls, [])
