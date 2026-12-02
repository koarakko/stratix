import unittest
from concurrent.futures import ThreadPoolExecutor

from services.exchange.ledger import Ledger, LedgerError, Posting


class Alias(str):
    pass


class HiddenPrefix(str):
    def startswith(self, *args):
        return False


class UnhashableName(str):
    __hash__ = None


class ForgedPosting(Posting):
    def __eq__(self, other):
        return True


class LedgerInputTypesTests(unittest.TestCase):
    def setUp(self):
        self.ledger = Ledger(protected_accounts={'alice'})
        self.ledger.post('fund', (Posting('issuer', 'BTC', -20), Posting('alice', 'BTC', 20)))
        self.ledger.reserve('r', 'alice', 'BTC', 10)
        self.entries = (Posting('alice', 'BTC', -1), Posting('bob', 'BTC', 1))

    def snapshot(self):
        return (self.ledger.transactions(), self.ledger._balances.copy(),
                self.ledger._held.copy(), self.ledger._reservations.copy(),
                self.ledger._fills.copy())

    def assert_rejected(self, action):
        before = self.snapshot()
        with self.assertRaises(LedgerError):
            action()
        self.assertEqual(self.snapshot(), before)

    def test_reserved_prefix_cannot_be_hidden(self):
        for name in ('reservation-settle:r', 'reservation-fill:f'):
            with self.subTest(name=name):
                self.assert_rejected(lambda: self.ledger.post(HiddenPrefix(name), self.entries))
        self.assertTrue(self.ledger.settle_partial('r', 'bob', 2, 'f'))
        self.assertFalse(self.ledger.settle_partial('r', 'bob', 2, 'f'))

    def test_reservation_id_validated_before_lookup(self):
        for invalid in ([], {}, None, 1, True, '', ' ', Alias('r'), UnhashableName('r')):
            for action in (lambda: self.ledger.reserve(invalid, 'alice', 'BTC', 10),
                           lambda: self.ledger.release(invalid),
                           lambda: self.ledger.settle(invalid, 'bob'),
                           lambda: self.ledger.settle_partial(invalid, 'bob', 2, 'f')):
                with self.subTest(invalid=invalid):
                    self.assert_rejected(action)
        self.assertTrue(self.ledger.release('r'))
        self.assertFalse(self.ledger.release('r'))

    def test_fill_retry_validates_all_fields(self):
        self.assertTrue(self.ledger.settle_partial('r', 'bob', 2, 'f'))
        for action in (lambda: self.ledger.settle_partial(Alias('r'), 'bob', 2, 'f'),
                       lambda: self.ledger.settle_partial('r', Alias('bob'), 2, 'f'),
                       lambda: self.ledger.settle_partial('r', 'bob', 2, Alias('f'))):
            self.assert_rejected(action)
        self.assertFalse(self.ledger.settle_partial('r', 'bob', 2, 'f'))

    def test_full_settlement_retry_validates_destination(self):
        self.assertTrue(self.ledger.settle('r', 'bob'))
        self.assert_rejected(lambda: self.ledger.settle('r', Alias('bob')))
        self.assertFalse(self.ledger.settle('r', 'bob'))

    def test_post_retry_rejects_polymorphic_id_and_posting(self):
        self.assertTrue(self.ledger.post('t', self.entries))
        self.assert_rejected(lambda: self.ledger.post(Alias('t'), self.entries))
        forged = (ForgedPosting('alice', 'BTC', -2), ForgedPosting('bob', 'BTC', 2))
        self.assert_rejected(lambda: self.ledger.post('t', forged))
        self.assert_rejected(lambda: self.ledger.post('new', forged))
        self.assertFalse(self.ledger.post('t', self.entries))

    def test_posting_names_and_protected_configuration(self):
        for account, asset in ((Alias('alice'), 'BTC'), ('alice', Alias('BTC'))):
            with self.assertRaises(LedgerError):
                Posting(account, asset, 1)
        for accounts in ('alice', '', [Alias('alice')], [UnhashableName('alice')]):
            with self.subTest(accounts=accounts), self.assertRaises(LedgerError):
                Ledger(protected_accounts=accounts)
        # Validate before deduplication can hide an invalid name.
        with self.assertRaises(LedgerError):
            Ledger(protected_accounts=['alice', Alias('alice')])
        self.assertIsInstance(Ledger(protected_accounts=iter(['alice', 'alice'])), Ledger)

    def test_reserve_and_read_reject_noncanonical_names(self):
        self.assert_rejected(lambda: self.ledger.reserve('new', Alias('alice'), 'BTC', 1))
        self.assert_rejected(lambda: self.ledger.reserve('new', 'alice', Alias('BTC'), 1))
        for method in (self.ledger.balance, self.ledger.available):
            for account, asset in ((Alias('alice'), 'BTC'), ('alice', []), ('', 'BTC')):
                self.assert_rejected(lambda: method(account, asset))

    def test_concurrent_invalid_and_valid_fill_retries(self):
        def attempt(i):
            if i % 2:
                try:
                    self.ledger.settle_partial(Alias('r'), 'bob', 2, 'f')
                except LedgerError:
                    return 'rejected'
                return 'accepted-invalid'
            return self.ledger.settle_partial('r', 'bob', 2, 'f')

        with ThreadPoolExecutor(max_workers=8) as pool:
            outcomes = list(pool.map(attempt, range(40)))
        self.assertEqual(outcomes.count('rejected'), 20)
        self.assertEqual(outcomes.count(True), 1)
        self.assertEqual(outcomes.count(False), 19)
        self.assertEqual(self.ledger.balance('bob', 'BTC'), 2)
        self.assertEqual(self.ledger.available('alice', 'BTC'), 10)
        self.assertEqual(len(self.ledger.transactions()), 2)


if __name__ == '__main__':
    unittest.main()
