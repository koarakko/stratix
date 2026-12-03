"""Integration coverage for ledger recovery through actual journal files."""

import tempfile
import unittest
from pathlib import Path

from services.exchange.command_log import CommandJournal
from services.exchange.ledger_journal_codec import encode_ledger_command
from services.exchange.ledger_recovery import LedgerRecoveryError, recover_ledger


class LedgerRecoveryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "ledger.jsonl"
        self.journal = CommandJournal(self.path)

    def append(self, sequence, operation, **fields):
        self.journal.append(sequence, encode_ledger_command(operation, **fields))

    def fund(self):
        self.append(
            1, "post", transaction_id="fund",
            postings=[
                {"account": "treasury", "asset": "BTC", "amount": -100},
                {"account": "buyer", "asset": "BTC", "amount": 100},
            ],
        )

    def recover(self, **options):
        return recover_ledger(self.journal, protected_accounts={"buyer"}, **options)

    def test_restart_reconstructs_postings_holds_and_fill_deduplication(self):
        self.fund()
        self.append(2, "reserve", reservation_id="r1", account="buyer", asset="BTC", amount=40)
        fill = dict(reservation_id="r1", destination="seller", amount=15, fill_id="fill-1")
        self.append(3, "settle_partial", **fill)
        self.append(4, "settle_partial", **fill)
        self.append(5, "reserve", reservation_id="r2", account="buyer", asset="BTC", amount=20)
        self.append(6, "settle", reservation_id="r2", destination="seller")
        self.append(7, "reserve", reservation_id="r3", account="buyer", asset="BTC", amount=10)
        self.append(8, "release", reservation_id="r3")
        before = self.path.read_bytes()

        first = recover_ledger(CommandJournal(self.path), protected_accounts={"buyer"})
        second = recover_ledger(CommandJournal(self.path), protected_accounts={"buyer"})
        self.assertEqual(first.transactions(), second.transactions())
        self.assertEqual(set(first.transactions()), {"fund", "reservation-fill:fill-1", "reservation-settle:r2"})
        self.assertEqual(first.balance("buyer", "BTC"), 65)
        self.assertEqual(first.available("buyer", "BTC"), 40)  # r1 still holds 25.
        self.assertEqual(first.balance("seller", "BTC"), 35)
        self.assertFalse(first.settle_partial(**fill))
        self.assertTrue(first.release("r1"))
        self.assertEqual(first.available("buyer", "BTC"), 65)
        self.assertEqual(second.available("buyer", "BTC"), 40)
        self.assertEqual(self.path.read_bytes(), before)

    def test_semantically_invalid_late_command_reports_sequence(self):
        self.fund()
        self.append(2, "reserve", reservation_id="r1", account="buyer", asset="BTC", amount=101)
        before = self.path.read_bytes()
        with self.assertRaisesRegex(LedgerRecoveryError, r"sequence 2 \(reserve\)"):
            self.recover()
        self.assertEqual(self.path.read_bytes(), before)

    def test_non_ledger_record_rejects_entire_snapshot(self):
        self.fund()
        self.journal.append(2, {"version": 1, "type": "cancel", "order_id": "x"})
        with self.assertRaisesRegex(LedgerRecoveryError, "cannot verify and plan"):
            self.recover()

    def test_truncated_journal_fails_closed(self):
        self.fund()
        original = self.path.read_bytes()
        self.path.write_bytes(original[: len(original) // 2])
        with self.assertRaisesRegex(LedgerRecoveryError, "cannot verify and plan"):
            self.recover()

    def test_replay_limit_rejects_snapshot(self):
        self.fund()
        self.append(2, "reserve", reservation_id="r1", account="buyer", asset="BTC", amount=10)
        with self.assertRaisesRegex(LedgerRecoveryError, "cannot verify and plan"):
            self.recover(max_commands=1)

    def test_empty_snapshot_leaves_path_absent(self):
        ledger = self.recover()
        self.assertEqual(ledger.transactions(), {})
        self.assertFalse(self.path.exists())
