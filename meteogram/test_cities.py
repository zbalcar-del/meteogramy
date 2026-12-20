"""Publikace měst nesmí ohrozit horskou část: města jdou na hosting až po ní a do seznamu až po nahrání dat."""
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import build_pages
import fetch
import update_hosting

NEW, OLD = '2026122012', '2026122006'


class FolderSftp:
    """SFTP nad místní složkou; fail = část cesty, na které přenos spadne."""
    def __init__(self, root, fail=None):
        self.root, self.fail, self.puts = Path(root), fail, []

    def open(self, path, mode='rb'):
        return open(self.root / path, mode)

    def get(self, remote, local):
        shutil.copyfile(self.root / remote, local)

    def put(self, local, remote):
        if self.fail and self.fail in remote:
            raise OSError('spojení přerušeno')
        self.puts.append(remote)
        shutil.copyfile(local, self.root / remote)

    def mkdir(self, path):
        (self.root / path).mkdir()

    def stat(self, path):
        return (self.root / path).stat()

    def posix_rename(self, a, b):
        (self.root / a).replace(self.root / b)


class PublishCitiesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data, self.remote = Path(tmp.name) / 'local', Path(tmp.name) / 'remote'
        (self.data / NEW / 'mesta').mkdir(parents=True)
        self.remote.mkdir()
        (self.data / 'index.json').write_text(json.dumps({'runs': [NEW, OLD], 'mesta': [NEW, OLD]}))
        for name in ('index.json', 'summary.json', 'praded.json', 'mesta/index.json', 'mesta/summary.json', 'mesta/praha.json'):
            (self.data / NEW / name).write_text('{}')
        patcher = patch.object(update_hosting, 'DATA', self.data)
        patcher.start()
        self.addCleanup(patcher.stop)

    def index(self):
        return json.loads((self.remote / 'index.json').read_text())

    def test_mountains_first_without_announcing_cities(self):
        sftp = FolderSftp(self.remote)
        self.assertTrue(update_hosting.publish(sftp, [OLD], [OLD]))
        self.assertEqual(self.index(), {'runs': [NEW, OLD], 'mesta': [OLD]})
        self.assertFalse([p for p in sftp.puts if 'mesta' in p])
        update_hosting.publish_cities(sftp, [NEW, OLD], [OLD])
        self.assertEqual(self.index(), {'runs': [NEW, OLD], 'mesta': [NEW, OLD]})
        self.assertTrue((self.remote / NEW / 'mesta/praha.json').exists())

    def test_index_has_no_cities_key_until_first_publication(self):
        update_hosting.publish(FolderSftp(self.remote), [OLD])
        self.assertEqual(self.index(), {'runs': [NEW, OLD]})

    def test_interrupted_city_upload_keeps_index_and_can_be_repeated(self):
        update_hosting.publish(FolderSftp(self.remote), [OLD], [OLD])
        with self.assertRaises(OSError):
            update_hosting.publish_cities(FolderSftp(self.remote, fail='praha'), [NEW, OLD], [OLD])
        self.assertEqual(self.index()['mesta'], [OLD])
        update_hosting.publish_cities(FolderSftp(self.remote), [NEW, OLD], [OLD])
        self.assertEqual(self.index()['mesta'], [NEW, OLD])

    def test_missing_city_data_is_not_published(self):
        (self.data / NEW / 'mesta/summary.json').unlink()
        sftp = FolderSftp(self.remote)
        with self.assertRaises(RuntimeError):
            update_hosting.publish_cities(sftp, [NEW], [])
        self.assertEqual(sftp.puts, [])

    def test_invalid_city_runs_are_rejected(self):
        self.assertEqual(update_hosting.read_runs(b'{"runs": []}', 'mesta'), [])
        with self.assertRaises(ValueError):
            update_hosting.read_runs(b'{"runs": [], "mesta": ["../x"]}', 'mesta')


class FetchCitiesTest(unittest.TestCase):
    def process(self, cities, failing=()):
        """Nejnovější i předchozí běh jsou stažené bez měst; vrací běhy, které se zpracovaly znovu."""
        done = []
        def process_run(run, urls, dest):
            done.append(run)
            if run in failing:
                raise OSError('rozpracovaný běh')
            dest.mkdir()
            (dest / 'index.json').write_text('{}')
        fields = {f: '' for f in (*fetch.FIELDS, fetch.OROGRAPHY)}
        with tempfile.TemporaryDirectory() as tmp:
            for run in (NEW, OLD):
                (Path(tmp) / run).mkdir()
                for name in ('index.json', 'summary.json'):
                    (Path(tmp) / run / name).write_text('{}')
            with patch.object(fetch, 'OUT', Path(tmp)), patch.object(fetch, 'CITIES', cities), patch.object(fetch, 'log'), \
                 patch.object(fetch, 'list_runs', return_value={NEW: fields, OLD: fields}), \
                 patch.object(fetch, 'write_summary', MagicMock()), patch.object(fetch, 'process_run', process_run):
                fetch.main()
        return done

    def test_only_latest_run_is_processed_again_for_cities(self):
        self.assertEqual(self.process([{'id': 'praha'}]), [NEW])
        self.assertEqual(self.process([{'id': 'praha'}], failing=(NEW,)), [NEW])
        self.assertEqual(self.process([]), [])


class CityPagesTest(unittest.TestCase):
    def test_pages_are_open_to_search_engines(self):
        cities = [{**c, 'node': {'lat': c['lat'], 'lon': c['lon'], 'alt': c['alt'], 'dist': 0.3}}
                  for c in build_pages.city_list() if c['id'] in ('praha', 'brno')]
        times = [f'2026-12-20T{h:02d}:00:00Z' for h in range(12, 24)]
        row = {'t': [1.0] * 12, 'gust': [5.0] * 12, 'prec': [0.0] * 12, 'snow': [0.0] * 12, 'sun': [0] * 12}
        with tempfile.TemporaryDirectory() as tmp:
            data, out = Path(tmp) / 'data', Path(tmp) / 'site'
            (data / NEW / 'mesta').mkdir(parents=True)
            (data / NEW / 'index.json').write_text(json.dumps({'places': []}))
            (data / NEW / 'mesta/index.json').write_text(json.dumps({'run': times[0], 'places': cities}))
            (data / NEW / 'mesta/summary.json').write_text(json.dumps({'times': times, 'places': {c['id']: row for c in cities}}))
            self.assertEqual(build_pages.write_city_pages(out, data, NEW), 3)
            for path in ('mesta', 'mesta/brno'):
                html = (out / path / 'index.html').read_text()
                self.assertNotIn('noindex', html)
                self.assertIn(f'<link rel="canonical" href="https://meteogramy.cz/{path}/">', html)

            self.assertIn('<h1 id="title">Počasí Brno <span>– meteogram ALADIN</span></h1>', html)


if __name__ == '__main__':
    unittest.main()
