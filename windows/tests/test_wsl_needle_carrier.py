"""Needle uses verified carrier sources or checksum-pinned public archives."""
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1] / 'wsl'
sys.path.insert(0, str(SOURCE))
import catalog_sources


class NeedleCarrierTests(unittest.TestCase):
    def test_selected_needle_and_changed_dependency_match_reviewed_source(self):
        pins = catalog_sources.revisions(['needle'])
        self.assertEqual(pins['needle'], '771d10e0e9ba6d2fba1934e960a776d2ace6f597')
        self.assertEqual(pins['needle/third_party/kilix-ml'], 'aa3489323ee74dc1661aa604e7145c5e14bcf500')
        self.assertEqual(pins['needle/third_party/kilix-tui-utils'], '860c0db951e3da59173d292217f5a2908cdb785e')
        hashes = json.loads((SOURCE / 'source-archives.json').read_text())
        for path, revision in pins.items():
            key = catalog_sources.repository(path) + '/' + revision
            self.assertRegex(hashes[key], r'^[0-9a-f]{64}$')

    def test_exact_repository_revision_and_destination_reach_packaged_engine(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(catalog_sources, '_carrier_engine') as loader:
            destination = Path(temp)/'needle'
            self.assertTrue(catalog_sources._needle_carrier(destination, 'a'*40))
            loader.return_value.assert_called_once_with('https://github.com/itsmygithubacct/kilix-needle.git', 'a'*40, destination)

    def test_complete_needle_closure_skips_public_archive_fallback(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(catalog_sources, '_needle_carrier', return_value=True) as acquire, \
                patch.object(catalog_sources, 'download', side_effect=AssertionError('network fallback')):
            root = Path(temp)
            pins = catalog_sources.materialize(['needle'], root/'source', root/'cache')
            acquire.assert_called_once_with(root/'source/needle', pins['needle'])
            self.assertEqual(len(pins), 5)

    def test_without_carrier_uses_exact_public_archives_for_all_needle_sources(self):
        hashes = json.loads((SOURCE / 'source-archives.json').read_text())

        def archive(url, target, expected):
            repo, _, pin = url.rsplit('/', 3)[1:]
            self.assertEqual(url, f'https://codeload.github.com/itsmygithubacct/{repo}/tar.gz/{pin}')
            self.assertEqual(expected, hashes[repo + '/' + pin])
            target.parent.mkdir(exist_ok=True)
            with tarfile.open(target, 'w:gz') as source:
                source.addfile(tarfile.TarInfo(f'{repo}-{pin}/{repo}.txt'))

        with tempfile.TemporaryDirectory() as temp, \
                patch.object(catalog_sources, '_needle_carrier', return_value=False), \
                patch.object(catalog_sources, 'download', side_effect=archive) as download:
            root = Path(temp)
            pins = catalog_sources.materialize(['needle'], root / 'source', root / 'cache')
            self.assertEqual(download.call_count, len(pins))
            for path in pins:
                self.assertTrue((root / 'source' / path / (catalog_sources.repository(path) + '.txt')).is_file())

    def test_rejected_carrier_does_not_fall_back_to_public_archives(self):
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(catalog_sources, '_needle_carrier', side_effect=ValueError('carrier digest mismatch')), \
                patch.object(catalog_sources, 'download') as download:
            with self.assertRaisesRegex(ValueError, 'carrier digest mismatch'):
                catalog_sources.materialize(['needle'], Path(temp) / 'source', Path(temp) / 'cache')
            download.assert_not_called()

    def test_missing_checksum_refuses_download_without_carrier(self):
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(catalog_sources, 'HERE', Path(temp)), \
                patch.object(catalog_sources, '_needle_carrier', return_value=False), \
                patch.object(catalog_sources, 'download') as download:
            root = Path(temp)
            (root / 'source-revisions.json').write_bytes((SOURCE / 'source-revisions.json').read_bytes())
            (root / 'source-archives.json').write_text('{}')
            with self.assertRaisesRegex(ValueError, 'verified source carrier: needle'):
                catalog_sources.materialize(['needle'], root / 'source', root / 'cache')
            download.assert_not_called()

    def test_combined_app_and_needle_carriers_skip_both_complete_closures(self):
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(catalog_sources, '_needle_carrier', return_value=True) as needle, \
                patch.object(catalog_sources, '_playalong_carrier', return_value=True) as app, \
                patch.object(catalog_sources, 'download', side_effect=AssertionError('network fallback')):
            pins = catalog_sources.materialize(['needle', 'apps/kilix-playalong'], Path(temp)/'source', Path(temp)/'cache')
            self.assertIn('needle', pins)
            self.assertIn('apps/kilix-playalong', pins)
            needle.assert_called_once(); app.assert_called_once()


if __name__ == '__main__':
    unittest.main()
