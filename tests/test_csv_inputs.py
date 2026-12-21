"""CSV input regressions. The browser test also needs Playwright and Chromium."""

import csv
import io
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from importlib.util import find_spec
from pathlib import Path

import canopy
import ui


def examples():
    return {p.name: p.read_bytes() for p in (ui.ROOT / 'examples').glob('*.csv')}


class CsvInputTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.files = examples()

    def cli(self, *args):
        for name, content in self.files.items():
            (self.folder / name).write_bytes(content)
        result = subprocess.run(
            [sys.executable, canopy.__file__, self.folder, *args],
            capture_output=True, encoding='utf-8', timeout=10,
        )
        for name, content in self.files.items():
            self.assertEqual((self.folder / name).read_bytes(), content)
        return result

    def assert_rejected(self, error, *args):
        result = self.cli(*args)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, '')
        self.assertIn(error, result.stderr)

    def test_pair_round_trip(self):
        people = ['Ada, A', 'Bo "B"']
        pair = io.StringIO()
        csv.writer(pair).writerow(people)
        for name, raw in self.files.items():
            self.files[name] = raw.replace(b'Ada', b'"Ada, A"').replace(b'Bo', b'"Bo ""B"""')
        result = self.cli('--pair', pair.getvalue().rstrip('\r\n'), '--pair', '"Ada, A",Cy')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, canopy.report(
            canopy.load(self.folder), [people, [people[0], 'Cy']], summarize=True))
        self.assert_rejected('only once', '--pair', pair.getvalue(), '--pair', '"Bo ""B""","Ada, A"')

    def test_bad_pair_records(self):
        for pair in ('Ada, A,Bo', 'Ada', 'Ada,"Bo', '"Ada"x,Bo', 'Ada,Bo\nBo,Cy'):
            with self.subTest(pair=pair):
                self.assert_rejected('--pair', '--pair', pair)
        for pair in ('"Ada",Ada', 'Ada,"Unknown"', 'Ada, Bo'):
            with self.subTest(pair=pair):
                self.assert_rejected('distinct known people', '--pair', pair)

    def test_invalid_utf8(self):
        self.files['availability.csv'] = b'shift,person\nMorning,R\xffe\n'
        self.files['qualifications.csv'] = b'person,role\nR\xfee,Supervisor\n'
        self.assert_rejected('availability.csv is not valid UTF-8')

    def test_malformed_quoting(self):
        for field in (b'"Supervisor', b'"Supervisor"x'):
            with self.subTest(field=field):
                self.files['roster.csv'] = b'shift,role,requires\nMorning,Supervisor,-\nMorning,Food,' + field
                self.assert_rejected('roster.csv: invalid')


@unittest.skipUnless(find_spec('playwright') and shutil.which('chromium'),
                     'requires Playwright and Chromium')
class BrowserUploadTests(unittest.TestCase):
    def test_invalid_uploads_block_analysis_until_replaced(self):
        from playwright.sync_api import expect, sync_playwright

        server = ui.BoundedHTTPServer(('127.0.0.1', 0), ui.Handler)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        with sync_playwright() as play, tempfile.TemporaryDirectory() as tmp:
            browser = play.chromium.launch(executable_path=shutil.which('chromium'))
            page = browser.new_page()
            submissions = []
            page.on('request', lambda r: submissions.append(r) if r.method == 'POST' else None)
            page.goto(f'http://127.0.0.1:{server.server_port}/')
            error = page.locator('#error')
            report = page.locator('#report')

            def upload(name, raw):
                page.set_input_files('#' + name, {
                    'name': name + '.csv', 'mimeType': 'text/csv', 'buffer': raw,
                })

            page.click('#example')
            expect(page.locator('#loaded')).to_contain_text('loaded')
            page.click('#analyze')
            expect(report).to_contain_text('2/2 slots covered')
            self.assertEqual(len(submissions), 1)

            availability = Path(tmp) / 'availability.csv'
            availability.write_bytes(b'shift,person\nS,R\xffe\n')
            page.set_input_files('#availability', availability)
            expect(error).to_contain_text('Availability CSV')
            upload('qualifications', b'person,role\nR\xfee,Lead\n')
            expect(error).to_contain_text('Qualifications CSV')
            upload('roster', b'shift,role,requires\nS,Lead,-\n')
            upload('training', b'person,role\n')
            page.fill('#first', '')
            page.fill('#second', '')
            page.click('#analyze')
            expect(error).to_contain_text('UTF-8')
            self.assertEqual(len(submissions), 1)
            expect(report).to_be_empty()
            expect(page.locator('#download')).to_be_disabled()
            expect(page.locator('#print')).to_be_disabled()

            # An actual U+FFFD encoded in UTF-8 is a valid part of an ID.
            availability.write_bytes('shift,person\nS,R�e\n'.encode('utf-8-sig'))
            page.set_input_files('#availability', availability)
            expect(error).not_to_contain_text('Availability CSV')
            expect(error).to_contain_text('Qualifications CSV')
            upload('qualifications', 'person,role\nR�e,Lead\n'.encode())
            page.click('#analyze')
            expect(report).to_contain_text('Absent: nobody - 1/1 slots covered')
            expect(report).to_contain_text('Absent: R�e - 0/1 slots covered')
            browser.close()
