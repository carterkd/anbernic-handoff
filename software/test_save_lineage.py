import struct,unittest
from save_lineage import BANK,continuation
from test_save_progress import fixture


def pair(counter=12):
    parent=fixture(counter=counter,other_counter=(counter-1)&0xffffffff)
    child=bytearray(fixture(minutes=28,counter=(counter+1)&0xffffffff,other_counter=counter))
    child[BANK:2*BANK]=parent[:BANK]
    return parent,bytes(child)


class LineageTests(unittest.TestCase):
    def test_exact_previous_bank_proves_continuation_without_changing_bytes(self):
        parent,child=pair();before=(bytes(parent),bytes(child))
        proof=continuation(parent,child)
        self.assertEqual(proof['proof'],'exact_previous_complete_save_bank')
        self.assertEqual((proof['ancestor_save_counter'],proof['descendant_save_counter']),(12,13))
        self.assertEqual((parent,child),before)
        self.assertIsNone(continuation(child,parent))

    def test_rotation_does_not_hide_the_exact_same_bank(self):
        parent,child=pair();child=bytearray(child)
        old=bytes(child[BANK:2*BANK]);child[BANK:2*BANK]=old[4096:]+old[:4096]
        self.assertIsNotNone(continuation(parent,bytes(child)))

    def test_forks_with_equal_location_clock_and_counters_stay_conflicts(self):
        parent,child=pair();changed=bytearray(parent)
        # An opaque stored byte differs. Equality of visible metadata is not proof.
        at=((6+12)%14)*4096;changed[at+100]^=1
        self.assertIsNone(continuation(bytes(changed),child))

    def test_auxiliary_changes_and_nonadjacent_counters_are_not_ignored(self):
        parent,child=pair();changed=bytearray(child);changed[-1]^=1
        self.assertIsNone(continuation(parent,bytes(changed)))
        changed=bytearray(child)
        for sector in range(14):struct.pack_into('<I',changed,sector*4096+4092,14)
        self.assertIsNone(continuation(parent,bytes(changed)))

    def test_incomplete_unknown_or_corrupt_metadata_never_proves_continuation(self):
        parent,child=pair()
        for raw in [b'bad',b'A'*131072]:self.assertIsNone(continuation(raw,child))
        changed=bytearray(child);changed[4084]=99
        self.assertIsNone(continuation(parent,bytes(changed)))
        changed=bytearray(child);changed[(13%14)*4096+14]^=1
        self.assertIsNone(continuation(parent,bytes(changed)))

    def test_counter_wrap_works_but_the_same_save_is_not_a_new_descendant(self):
        parent,child=pair(0xffffffff)
        proof=continuation(parent,child)
        self.assertEqual(proof['descendant_save_counter'],0)
        self.assertIsNone(continuation(parent,parent))
