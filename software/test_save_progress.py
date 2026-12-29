import struct,unittest
from save_progress import read_progress,public_summary

def fixture(hours=3,minutes=27,map_group=3,map_number=84,counter=12,other_counter=11):
    raw=bytearray(131072)
    for bank,number,clock in [(0,counter,hours),(14,other_counter,1)]:
        for identity in range(14):
            at=(bank+(identity+number)%14)*4096
            if identity==0:
                raw[at:at+8]=bytes([0xce,0xbf,0xcd,0xce,255,255,255,255])
                struct.pack_into('<H',raw,at+14,clock);raw[at+16]=minutes;raw[at+17]=10
            if identity==1:raw[at+4:at+6]=bytes([map_group,map_number])
            length=0xf24 if identity==0 else 0xff4
            total=sum(int.from_bytes(raw[i:i+4],'little') for i in range(at,at+length,4))&0xffffffff
            crc=((total&65535)+(total>>16))&65535
            struct.pack_into('<HHII',raw,at+4084,identity,crc,0x01121999,number)
    return bytes(raw)

class ProgressTests(unittest.TestCase):
    def test_reads_newest_complete_save_and_leaves_every_byte_unchanged(self):
        raw=fixture();before=bytes(raw);result=read_progress(raw)
        self.assertEqual(result['trainer'],'TEST');self.assertEqual(result['location'],'Fallshore City')
        self.assertEqual(result['play_time'],'3:27');self.assertEqual(raw,before)

    def test_bad_new_metadata_checksum_falls_back_to_older_valid_bank(self):
        raw=bytearray(fixture());start=(0+12)%14*4096;raw[start+14]=7
        self.assertEqual(read_progress(bytes(raw))['hours'],1)

    def test_incomplete_or_unknown_format_never_creates_progress(self):
        self.assertIsNone(read_progress(b'A'*131072))
        self.assertIsNone(read_progress(b'bad size'))
        raw=bytearray(fixture());raw[4092]^=1;raw[14*4096+4092]^=1
        self.assertIsNone(read_progress(bytes(raw)))

    def test_unknown_location_keeps_clock_and_does_not_guess_a_town(self):
        result=read_progress(fixture(map_number=250))
        self.assertIsNone(result['location']);self.assertEqual(result['play_time'],'3:27')

    def test_counter_wrap_is_supported(self):
        self.assertEqual(read_progress(fixture(counter=0,other_counter=0xffffffff))['hours'],3)

    def test_recorded_upload_date_stays_separate_from_game_clock(self):
        text=public_summary({'save_time_utc':'2026-12-29T17:47:19Z','save_time_kind':'delta_upload'},read_progress(fixture()))
        self.assertIn('Fallshore City',text);self.assertIn('3:27 played',text)
        self.assertIn('Last save uploaded from Delta:',text);self.assertIn('12:47 PM EST',text)
