import unittest
import latest_save as latest

A=latest.INITIAL
B='b'*64
C='c'*64
D='d'*64


class LatestTests(unittest.TestCase):
    def test_phone_progress_after_long_break_is_selected(self):
        result=latest.resolve({},A,B)
        self.assertEqual(result['selected_sha256'],B)
        self.assertEqual(result['state'],'phone-ahead')
        self.assertIn(A,result['allowed_local_sha256'])

    def test_handheld_progress_is_selected(self):
        result=latest.resolve({},B,A)
        self.assertEqual(result['selected_sha256'],B)
        self.assertEqual(result['selected_source'],'Anbernic')

    def test_same_bytes_establish_an_agreement(self):
        result=latest.resolve({},B,B)
        self.assertEqual(result['state'],'agreed')
        self.assertEqual(result['base_sha256'],B)
        self.assertEqual(result['selected_source'],'Both')

    def test_separate_offline_progress_has_no_invented_winner(self):
        result=latest.resolve({},B,C)
        self.assertEqual(result['state'],'conflict')
        self.assertIsNone(result['selected_sha256'])
        self.assertEqual(result['allowed_local_sha256'],[])

    def test_device_acknowledgment_allows_later_handheld_continuation(self):
        before=latest.resolve({},A,B)
        result=latest.resolve(before,C,B,acknowledged=B)
        self.assertEqual(result['state'],'handheld-ahead')
        self.assertEqual(result['selected_sha256'],C)

    def test_proven_historical_phone_import_allows_later_phone_progress(self):
        before=latest.resolve({},B,A)
        result=latest.resolve(before,B,C,acknowledged=B)
        self.assertEqual(result['state'],'phone-ahead')
        self.assertEqual(result['selected_sha256'],C)

    def test_replayed_older_phone_does_not_replace_latest_handheld(self):
        before=latest.resolve({},B,B)
        result=latest.resolve(before,C,A)
        self.assertEqual(result['selected_sha256'],C)

    def test_replayed_older_handheld_does_not_replace_latest_phone(self):
        before=latest.resolve({},B,B)
        result=latest.resolve(before,A,C)
        self.assertEqual(result['selected_sha256'],C)

    def test_both_replayed_older_copies_do_not_undo_later_agreement(self):
        before=latest.resolve({},B,B)
        result=latest.resolve(before,A,A)
        self.assertEqual(result['selected_sha256'],B)
        self.assertEqual(result['state'],'waiting-phone')

    def test_retired_device_acknowledgment_cannot_move_base_backwards(self):
        before=latest.resolve({},B,B)
        result=latest.resolve(before,C,B,acknowledged=A)
        self.assertEqual(result['base_sha256'],B)

    def test_unknown_current_local_progress_is_never_authorized_for_replacement(self):
        result=latest.resolve({},A,B)
        self.assertNotIn(D,result['allowed_local_sha256'])

    def test_pending_phone_keeps_a_verified_selection(self):
        result=latest.resolve({},B,A,phone_pending=True)
        self.assertEqual(result['state'],'waiting-phone')
        self.assertEqual(result['selected_sha256'],B)

    def test_unavailable_phone_retains_handheld(self):
        self.assertEqual(latest.resolve({},B)['selected_sha256'],B)

    def test_wrong_game_or_malformed_agreement_is_rejected(self):
        with self.assertRaises(ValueError):latest.resolve({'format':1,'rom_sha256':'wrong'},A,B)
        with self.assertRaises(ValueError):latest.resolve({},'../bad',B)

    def test_exact_bank_parent_selects_phone_without_fabricating_an_agreement(self):
        before=latest.resolve({},A,A)
        result=latest.resolve(before,B,C,verified_parent=B)
        self.assertEqual(result['state'],'phone-ahead')
        self.assertEqual(result['selected_sha256'],C)
        self.assertEqual(result['base_sha256'],A)
        self.assertNotIn(B,result['agreed_history'])
        self.assertIn(B,result['allowed_local_sha256'])

    def test_exact_bank_parent_can_also_prove_handheld_continuation(self):
        result=latest.resolve({},B,C,verified_parent=C)
        self.assertEqual(result['selected_source'],'Anbernic')
        self.assertEqual(result['selected_sha256'],B)

    def test_bank_parent_must_identify_an_actual_verified_choice(self):
        with self.assertRaises(ValueError):latest.resolve({},B,C,verified_parent=D)
        with self.assertRaises(ValueError):latest.resolve({},B,verified_parent=B)


if __name__=='__main__':unittest.main()
