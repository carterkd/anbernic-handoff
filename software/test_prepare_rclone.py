from pathlib import Path
from unittest.mock import patch
import hashlib,io,tempfile,unittest,zipfile
import prepare_rclone as setup

class DependencyTests(unittest.TestCase):
    def test_verified_cache_avoids_all_network_and_package_installation(self):
        with tempfile.TemporaryDirectory() as name:
            target=Path(name)/'rclone';target.write_bytes(b'fixture')
            with patch.object(setup,'BINARY_SHA256',hashlib.sha256(b'fixture').hexdigest()):
                self.assertEqual(setup.prepare(target,opener=lambda *a,**k:self.fail('Network')),'verified-cache')

    def test_archive_and_binary_are_both_checked_before_atomic_install(self):
        raw=io.BytesIO()
        with zipfile.ZipFile(raw,'w') as archive:archive.writestr(setup.MEMBER,b'fixture')
        data=raw.getvalue()
        with tempfile.TemporaryDirectory() as name:
            target=Path(name)/'rclone';target.write_bytes(b'corrupt cache')
            with patch.object(setup,'ZIP_SHA256',hashlib.sha256(data).hexdigest()),patch.object(setup,'BINARY_SHA256',hashlib.sha256(b'fixture').hexdigest()):
                self.assertEqual(setup.prepare(target,opener=lambda *a,**k:io.BytesIO(data)),'verified-download')
            self.assertEqual(target.read_bytes(),b'fixture')

    def test_invalid_archive_cannot_replace_the_old_file(self):
        with tempfile.TemporaryDirectory() as name:
            target=Path(name)/'rclone';target.write_bytes(b'old')
            with self.assertRaises(ValueError):setup.prepare(target,opener=lambda *a,**k:io.BytesIO(b'invalid'))
            self.assertEqual(target.read_bytes(),b'old')
