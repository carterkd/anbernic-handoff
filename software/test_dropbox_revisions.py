from pathlib import Path
import hashlib
import io
import json
import tempfile
import unittest
from unittest.mock import Mock
import delta_readonly_sync as delta
import dropbox_revisions as revisions


class RevisionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.game={'title':'Fixture','delta_identifier':'1'*40,'rom_sha1':'2'*40,
                   'rom_sha256':'3'*64,'accepted_save_sizes':[131072]}
        self.config={'cache':self.tmp.name,'games':[self.game]}
        self.record_path,self.save_path=revisions.paths(self.game)
        self.a=b'A'*131072;self.b=b'B'*131072
        self.record_a=self.record(self.a,'222222222')
        self.record_b=self.record(self.b,'444444444')
        self.current='111111111'
        self.reader=revisions.DropboxReader('synthetic-test-credential')
        self.downloads={
            (self.record_path.casefold(),'111111111'):(self.record_a,self.meta(self.record_path,self.record_a,'111111111','record-id')),
            (self.save_path.casefold(),'222222222'):(self.a,self.meta(self.save_path,self.a,'222222222','save-id')),
            (self.record_path.casefold(),'333333333'):(self.record_b,self.meta(self.record_path,self.record_b,'333333333','record-id')),
            (self.save_path.casefold(),'444444444'):(self.b,self.meta(self.save_path,self.b,'444444444','save-id'))}
        self.head_save='222222222'
        self.reader.request=self.request

    def tearDown(self):self.tmp.cleanup()

    def record(self,data,rev):
        sha1=hashlib.sha1(data).hexdigest()
        return json.dumps({'type':'GameSave','identifier':self.game['delta_identifier'],
          'relationships':{'game':{'identifier':self.game['delta_identifier']}},'record':{'sha1':sha1},
          'files':[{'identifier':'gameSave','remoteIdentifier':self.save_path.lower(),
                    'versionIdentifier':rev,'sha1Hash':sha1,'size':len(data)}]}).encode()

    def meta(self,path,data,rev,identity):
        return {'path_lower':path.lower(),'id':identity,'rev':rev,'size':len(data),
                'content_hash':revisions.content_hash(data),'server_modified':'2026-12-29T03:00:00Z'}

    def request(self,route,args,limit=1024*1024,download=False):
        if download:
            rev=args.get('rev',self.current)
            data,metadata=self.downloads[(args['path'].casefold(),rev)]
            return data,dict(metadata)
        if route=='files/get_metadata':
            path=args['path'].casefold()
            if path==self.record_path.casefold():return self.downloads[(path,self.current)][1]
            return self.downloads[(path,self.head_save)][1]
        if route=='files/list_revisions':
            return {'is_deleted':False,'entries':[self.downloads[(self.record_path.casefold(),self.current)][1],self.downloads[(self.record_path.casefold(),'111111111')][1]]}
        raise AssertionError('Unexpected endpoint')

    def test_pinned_published_bytes_are_used_while_newer_head_is_pending(self):
        self.head_save='444444444'
        data,metadata,status=revisions.capture(self.config,self.reader)
        self.assertEqual(data,self.a)
        self.assertTrue(status['phone_pending'])
        self.assertEqual(metadata['provider_save_rev'],'222222222')

    def test_unchanged_capture_does_not_create_pointer_churn(self):
        revisions.capture(self.config,self.reader)
        pointer=Path(self.tmp.name)/self.game['rom_sha1']/'latest.json'
        before=pointer.read_bytes()
        revisions.capture(self.config,self.reader)
        self.assertEqual(pointer.read_bytes(),before)

    def test_another_game_record_or_attachment_path_is_rejected(self):
        raw=json.loads(self.record_a);raw['identifier']='0'*40
        with self.assertRaises(delta.NotReady):revisions.record_attachment(json.dumps(raw).encode(),self.game)
        raw=json.loads(self.record_a);raw['files'][0]['remoteIdentifier']='/Delta Emulator/another-game'
        with self.assertRaises(delta.NotReady):revisions.record_attachment(json.dumps(raw).encode(),self.game)

    def test_pinned_download_must_return_the_requested_revision(self):
        data,meta=self.downloads[(self.save_path.casefold(),'222222222')]
        self.downloads[(self.save_path.casefold(),'222222222')]=(data,dict(meta,rev='555555555'))
        with self.assertRaises(delta.NotReady):revisions.capture(self.config,self.reader)

    def test_record_change_during_capture_keeps_existing_cache(self):
        original=self.reader.metadata
        self.reader.metadata=lambda path:dict(original(path),rev='555555555') if path==self.record_path else original(path)
        with self.assertRaises(delta.NotReady):revisions.capture(self.config,self.reader)
        self.assertFalse((Path(self.tmp.name)/self.game['rom_sha1']/'latest.json').exists())

    def test_malformed_relationships_are_rejected(self):
        for value in [[],None,'invalid']:
            raw=json.loads(self.record_a);raw['relationships']=value
            with self.assertRaises(delta.NotReady):revisions.record_attachment(json.dumps(raw).encode(),self.game)

    def test_published_revision_history_proves_a_real_intermediate_import(self):
        self.current='333333333';self.head_save='444444444'
        data,metadata,status=revisions.capture(self.config,self.reader)
        self.assertEqual(data,self.b)
        proof=revisions.historical_agreement(self.reader,self.game,status,self.a)
        self.assertEqual(proof['record_revision'],'111111111')
        self.assertEqual(proof['attachment_revision'],'222222222')

    def test_unknown_intermediate_bytes_cannot_establish_an_agreement(self):
        self.current='333333333';self.head_save='444444444'
        data,metadata,status=revisions.capture(self.config,self.reader)
        self.assertIsNone(revisions.historical_agreement(self.reader,self.game,status,b'C'*131072))

    def test_only_read_endpoints_are_available(self):
        reader=revisions.DropboxReader('synthetic')
        with self.assertRaises(ValueError):reader.request('files/upload',{})

    def test_provider_content_hash_and_response_size_are_checked(self):
        reader=revisions.DropboxReader('synthetic')
        class Response(io.BytesIO):
            headers={'Dropbox-API-Result':json.dumps({'size':3,'content_hash':'0'*64})}
        reader._opener=Mock()
        reader._opener.open.return_value=Response(b'abc')
        with self.assertRaises(delta.NotReady):reader.download(self.save_path)
        reader._opener.open.return_value=Response(b'abcdefgh')
        with self.assertRaises(delta.NotReady):reader.download(self.save_path,limit=3)


if __name__=='__main__':unittest.main()
