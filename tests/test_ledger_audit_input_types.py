import unittest
from collections import namedtuple

from services.exchange.ledger import Ledger, Posting
from services.exchange.ledger_audit import LedgerAuditError, audit_transactions


Record = namedtuple('Record', 'account asset amount')


class Alias(str):
    pass


class EmptyIteration(list):
    def __iter__(self):
        return iter(())


class AliasKey(tuple):
    pass


class AuditInputTypesTests(unittest.TestCase):
    def setUp(self):
        self.entries = (Record('issuer', 'BTC', -10), Record('alice', 'BTC', 10))
        self.tx = {'fund': self.entries}

    def test_transaction_id_subclass(self):
        with self.assertRaises(LedgerAuditError):
            audit_transactions({Alias('fund'): self.entries})

    def test_posting_names_are_exact_strings(self):
        for record in (Record(Alias('alice'), 'BTC', 10), Record('alice', Alias('BTC'), 10)):
            with self.subTest(record=record), self.assertRaises(LedgerAuditError):
                audit_transactions({'fund': (self.entries[0], record)})

    def test_posting_container_cannot_hide_entries(self):
        with self.assertRaises(LedgerAuditError):
            audit_transactions({'fund': EmptyIteration(self.entries)}, {})

    def test_expected_keys_are_canonical_even_for_zero_amounts(self):
        for key in ((Alias('alice'), 'BTC'), ('alice', Alias('BTC')), AliasKey(('alice', 'BTC'))):
            with self.subTest(key=key), self.assertRaises(LedgerAuditError):
                audit_transactions({}, {key: 0})

    def test_real_ledger_and_structural_postings_remain_supported(self):
        ledger = Ledger(protected_accounts={'alice'})
        ledger.post('fund', (Posting('issuer', 'BTC', -10), Posting('alice', 'BTC', 10)))
        ledger.reserve('r', 'alice', 'BTC', 5)
        ledger.settle_partial('r', 'bob', 2, 'f')
        expected = {('issuer', 'BTC'): -10, ('alice', 'BTC'): 8, ('bob', 'BTC'): 2}
        self.assertEqual(audit_transactions(ledger.transactions(), expected), expected)
        self.assertEqual(audit_transactions(self.tx), {('issuer', 'BTC'): -10, ('alice', 'BTC'): 10})


if __name__ == '__main__':
    unittest.main()
