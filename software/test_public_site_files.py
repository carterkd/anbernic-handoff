from pathlib import Path
import tempfile,unittest
from public_site_files import FRONTEND_ASSETS
from publish_site import copy_public_site

class PublicFiles(unittest.TestCase):
    def test_all_current_assets_publish_including_live_check_module(self):
        with tempfile.TemporaryDirectory() as base:
            root=Path(base);dist=root/'dist';out=root/'out';dist.mkdir();out.mkdir()
            (out/'.git').mkdir()
            for name in (*FRONTEND_ASSETS,'packet.json','status.json','.nojekyll'):
                (dist/name).write_text('fixture')
            copy_public_site(dist,out)
            self.assertEqual({p.name for p in out.iterdir()},{'.git',*(p.name for p in dist.iterdir())})
            self.assertEqual((out/'on-demand.js').read_text(),'fixture')

    def test_plain_saves_secrets_and_directories_are_rejected_before_cleanup(self):
        for member in ['private.sav','id_ed25519','rclone.conf','unexpected']:
            with self.subTest(member=member),tempfile.TemporaryDirectory() as base:
                root=Path(base);dist=root/'dist';out=root/'out';dist.mkdir();out.mkdir()
                (out/'preserved').write_text('original')
                (dist/member).write_text('private fixture')
                with self.assertRaises(ValueError):copy_public_site(dist,out)
                self.assertEqual((out/'preserved').read_text(),'original')

    def test_symlink_is_rejected_even_with_an_allowed_name(self):
        with tempfile.TemporaryDirectory() as base:
            root=Path(base);dist=root/'dist';out=root/'out';dist.mkdir();out.mkdir()
            (root/'private').write_text('private fixture');(dist/'index.html').symlink_to(root/'private')
            with self.assertRaises(ValueError):copy_public_site(dist,out)

if __name__=='__main__':unittest.main()
