from pathlib import Path
import hashlib
import json
import tempfile
import unittest
import delta_readonly_sync as delta
import handheld_phone_export as exporter
import sync_resolution as resolution


class ResolutionIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.cache=Path(self.tmp.name)
        self.a=b'A'*131072;self.b=b'B'*131072;self.c=b'C'*131072
        self.key=lambda data:hashlib.sha256(data).hexdigest()
        self.root=self.cache/'handoff-state'/exporter.ROM_SHA1
        delta.atomic(self.root/'latest.json',{'format':1,'rom_sha256':exporter.ROM_SHA256,
            'base_sha256':self.key(self.a),'agreed_history':[self.key(self.a)],
            'selected_sha256':self.key(self.a),'selected_source':'Both'})
        self.status={'phone_published_verified':True,'phone_pending':False}

    def tearDown(self):self.tmp.cleanup()

    def build(self,handheld,phone,ack=None,phone_stamp='2026-12-29T02:00:00Z'):
        key=self.key(phone)
        delta.atomic(self.cache/exporter.ROM_SHA1/(key+'.sav'),phone)
        d={'source_commit':'a'*40,'captured_at':'2026-12-30T03:00:00Z','sha256':self.key(handheld)}
        p={'captured_utc':phone_stamp,'provider_record_utc':phone_stamp,'sha256':key,
           'rom_sha1':exporter.ROM_SHA1,'rom_sha256':exporter.ROM_SHA256,
           'delta_identifier':exporter.DELTA_ID,'bytes':len(phone),'save_file':key+'.sav'}
        delta.atomic(self.cache/exporter.ROM_SHA1/'latest.json',p)
        return resolution.build(self.cache,handheld,d,phone,p,self.status,device_ack=ack)

    def test_phone_only_continuation_is_selected_despite_older_clock(self):
        result=self.build(self.a,self.b)
        self.assertEqual(result['selected_source'],'Delta')
        self.assertEqual(result['selected_sha256'],self.key(self.b))
        public=resolution.payload(self.cache,result,'b'*40)
        self.assertEqual(public['format'],2)
        selected=[item for item in public['saves'] if item['save_sha256']==public['selected_sha256']][0]
        self.assertEqual(selected['source'],'Delta')
        self.assertEqual(selected['source_commit'],'b'*40)

    def test_handheld_origin_selection_does_not_fabricate_phone_agreement(self):
        result=self.build(self.b,self.a)
        self.assertEqual(result['selected_source'],'Anbernic')
        self.assertEqual(result['base_sha256'],self.key(self.a))
        next_state=self.build(self.b,self.c)
        self.assertEqual(next_state['action'],'conflict')

    def test_phone_timestamp_is_identified_as_upload_not_cloud_check(self):
        result=self.build(self.a,self.b,phone_stamp='2026-12-28T21:00:00Z')
        selected=[s for s in result['saves'] if s['save_sha256']==result['selected_sha256']][0]
        self.assertEqual(selected['save_time_utc'],'2026-12-28T21:00:00Z')
        self.assertEqual(selected['save_time_kind'],'delta_upload')

    def test_native_file_time_remains_distinct_from_backup_capture_time(self):
        d=resolution.descriptor('Anbernic',self.key(self.b),'2026-12-29T12:00:00Z',
            'a'*40,save_time='2026-12-28T21:00:00Z',time_kind='file_updated')
        self.assertEqual(d['save_time_utc'],'2026-12-28T21:00:00Z')
        self.assertEqual(d['backed_up_utc'],'2026-12-29T12:00:00Z')

    def test_existing_page_notice_contains_save_details_without_hiding_a_warning(self):
        result=self.build(self.b,self.a)
        result['notice']='Important preserved warning.'
        public=resolution.payload(self.cache,result,'b'*40)
        self.assertTrue(public['notice'].startswith('Important preserved warning.'))
        self.assertIn('Save backed up:',public['notice'])
        self.assertTrue(public['notice'].endswith(public['save_summary_text']))

    def test_real_device_phone_acknowledgment_allows_new_handheld_progress(self):
        self.build(self.a,self.b)
        result=self.build(self.c,self.b,{'sha256':self.key(self.b)})
        self.assertEqual(result['action'],'handheld-ahead')
        self.assertEqual(result['selected_sha256'],self.key(self.c))

    def test_unknown_device_acknowledgment_is_ignored(self):
        result=self.build(self.b,self.c,{'sha256':'0'*64})
        self.assertEqual(result['action'],'conflict')

    def test_shared_bytes_are_one_both_entry(self):
        result=self.build(self.b,self.b)
        self.assertEqual(result['state'],'agreed')
        self.assertEqual(len(result['saves']),1)
        self.assertEqual(result['saves'][0]['source'],'Both')

    def test_unchanged_cloud_capture_does_not_churn_state(self):
        self.build(self.a,self.b)
        pointer=self.root/'latest.json';before=pointer.read_bytes()
        self.build(self.a,self.b)
        self.assertEqual(pointer.read_bytes(),before)

    def test_conflict_retains_two_byte_exact_choices_and_no_default(self):
        result=self.build(self.b,self.c)
        public=resolution.payload(self.cache,result,'b'*40)
        self.assertEqual(public['state'],'conflict')
        self.assertIsNone(public['selected_sha256'])
        self.assertEqual(len(public['saves']),2)
        for data in [self.b,self.c]:self.assertEqual((self.root/'versions'/(self.key(data)+'.sav')).read_bytes(),data)

    def test_corrupt_unselected_archive_blocks_publication(self):
        result=self.build(self.a,self.b)
        (self.root/'versions'/(self.key(self.a)+'.sav')).write_bytes(b'corrupt')
        with self.assertRaises(ValueError):resolution.payload(self.cache,result,'b'*40)

    def test_wrong_game_cached_pointer_is_rejected(self):
        self.build(self.a,self.b)
        path=self.cache/exporter.ROM_SHA1/'latest.json';p=json.loads(path.read_text());p['rom_sha256']='0'*64;delta.atomic(path,p)
        with self.assertRaises(ValueError):resolution.cached_phone(self.cache)

    def test_exact_nested_save_bank_resolves_false_conflict_and_keeps_both_versions(self):
        from test_save_lineage import pair
        parent,child=pair()
        result=self.build(parent,child)
        self.assertEqual(result['state'],'phone-ahead')
        self.assertEqual(result['selected_sha256'],self.key(child))
        self.assertEqual(result['base_sha256'],self.key(self.a))
        self.assertNotIn(self.key(parent),result['agreed_history'])
        self.assertEqual(result['continuation_proof']['ancestor_sha256'],self.key(parent))
        proof=self.root/'continuations'/(self.key(child)+'.json')
        self.assertTrue(proof.is_file())
        self.assertFalse((self.cache/'handoff-agreements').exists())
        for raw in [parent,child]:self.assertEqual((self.root/'versions'/(self.key(raw)+'.sav')).read_bytes(),raw)
        before=(self.root/'latest.json').read_bytes();self.build(parent,child)
        self.assertEqual((self.root/'latest.json').read_bytes(),before)

    def test_nested_bank_does_not_promote_an_unfinished_phone_upload(self):
        from test_save_lineage import pair
        parent,child=pair();self.status['phone_pending']=True
        result=self.build(parent,child)
        self.assertEqual(result['state'],'conflict')
        self.assertNotIn('continuation_proof',result)


if __name__=='__main__':unittest.main()
