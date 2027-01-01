import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from core.clients.transactions_client import TransactionsClient
from core.helpers.transaction_fingerprint import transaction_fingerprint
from core.models.account import Account
from core.models.creation_result import CreationResult
from worker.processors.ofx_processor import OFXProcessor


def _run(
    existing,
    check_duplicates,
    rows=None,
    dry_run=False,
    ignore_name=False,
):
    account = Account(
        sure_account_id="sure-1",
        bank_name="Bank",
        bank_id="bank",
        account_id="acc",
        account_name="Everyday",
        check_duplicates=check_duplicates,
        check_duplicates_ignore_name=ignore_name,
    )
    parser = Mock()
    parser.parse.return_value = rows or [{
        "bank_id": "bank",
        "account_id": "acc",
        "transaction_id": "FITID-1",
        "date": "2026-01-05",
        "amount": 10.0,
        "description": "Coffee",
        "currency": "AUD",
        "type": "debit",
    }]
    api_client = Mock()
    api_client.get_accounts.return_value = [{"id": "sure-1"}]
    api_client.get_transactions_by_date.return_value = existing
    api_client.find_exact_transaction_id.side_effect = (
        TransactionsClient.find_exact_match_id
    )
    api_client.find_duplicate_transaction_id.side_effect = (
        TransactionsClient.find_duplicate_match_id
    )
    api_client.create_transaction.return_value = CreationResult(True, False)
    counter = iter(range(1, 100))

    def store(**values):
        return SimpleNamespace(
            id=next(counter),
            delivery_mode=values["delivery_mode"],
            delivery_status="pending",
            date=values["date"],
            amount=values["amount"],
            description=values["description"],
        ), True

    processor = OFXProcessor(
        parser=parser,
        api_client=api_client,
        valid_mappings={account.account_ref: account},
        stats=Mock(),
        dry_run=dry_run,
    )
    with (
        patch(
            "worker.processors.ofx_processor.store_imported_transaction",
            side_effect=store,
        ),
        patch("worker.processors.ofx_processor.update_delivery_result") as update,
        patch("worker.processors.ofx_processor.upsert_account_sync"),
        patch("worker.processors.ofx_processor.move"),
        patch("worker.processors.ofx_processor.archive_file", return_value="x"),
        patch("worker.processors.ofx_processor.log"),
    ):
        processor.process("a.ofx")
    return api_client, update


def _manual_entry(**overrides):
    entry = {
        "id": "manual-1",
        "account_id": "sure-1",
        "date": "2026-01-05",
        "amount": "10.00",
        "name": "Coffee",
        "currency": "AUD",
        "source": None,
        "external_id": None,
    }
    entry.update(overrides)
    return entry


class PushDuplicateTests(unittest.TestCase):
    def test_fitid_is_sent_as_external_id(self):
        api_client, _ = _run([], check_duplicates=True)
        sent = api_client.create_transaction.call_args.kwargs["transaction"]
        self.assertEqual(sent.external_id, "FITID-1")
        self.assertEqual(sent.source, "sure-sync")

    def test_fingerprint_is_the_external_id_without_a_fitid(self):
        rows = [{
            "bank_id": "bank",
            "account_id": "acc",
            "date": "2026-01-05",
            "amount": 10.0,
            "description": "Coffee",
            "currency": "AUD",
            "type": "debit",
        }]
        api_client, _ = _run([], check_duplicates=True, rows=rows)
        sent = api_client.create_transaction.call_args.kwargs["transaction"]
        self.assertTrue(sent.external_id.startswith("v1:"))

    def test_same_day_and_amount_is_skipped_when_enabled(self):
        api_client, update = _run([_manual_entry()], check_duplicates=True)
        api_client.create_transaction.assert_not_called()
        self.assertEqual(update.call_args.args[1], "duplicate")
        self.assertEqual(update.call_args.kwargs["external_id"], "manual-1")

    def test_different_name_is_created_unless_name_is_ignored(self):
        existing = [_manual_entry(name="Morning latte")]
        api_client, _ = _run(existing, check_duplicates=True)
        api_client.create_transaction.assert_called_once()
        api_client, update = _run(
            existing, check_duplicates=True, ignore_name=True
        )
        api_client.create_transaction.assert_not_called()
        self.assertEqual(update.call_args.args[1], "duplicate")

    def test_same_day_and_amount_is_created_when_disabled(self):
        api_client, _ = _run([_manual_entry()], check_duplicates=False)
        api_client.create_transaction.assert_called_once()

    def test_one_existing_entry_is_claimed_once(self):
        row = {
            "bank_id": "bank",
            "account_id": "acc",
            "date": "2026-01-05",
            "amount": 10.0,
            "description": "Coffee",
            "currency": "AUD",
            "type": "debit",
        }
        rows = [
            {**row, "transaction_id": "A"},
            {**row, "transaction_id": "B"},
        ]
        api_client, _ = _run(
            [_manual_entry()], check_duplicates=True, rows=rows
        )
        self.assertEqual(api_client.create_transaction.call_count, 1)
        sent = api_client.create_transaction.call_args.kwargs["transaction"]
        self.assertEqual(sent.external_id, "B")

    def test_existing_fitid_entry_is_skipped_even_when_disabled(self):
        existing = [_manual_entry(
            id="ours", source="sure-sync", external_id="FITID-1"
        )]
        api_client, update = _run(existing, check_duplicates=False)
        api_client.create_transaction.assert_not_called()
        self.assertEqual(update.call_args.args[1], "duplicate")

    def test_entry_sent_under_the_old_fingerprint_is_recognised(self):
        fingerprint = transaction_fingerprint(
            account_ref="bank:acc",
            transaction_date="2026-01-05",
            amount="-10.0",
            currency="AUD",
            description="Coffee",
            payee=None,
            source_transaction_id="FITID-1",
        )
        existing = [_manual_entry(
            id="ours", source="sure-sync", external_id=fingerprint
        )]
        api_client, _ = _run(existing, check_duplicates=False)
        api_client.create_transaction.assert_not_called()

    def test_other_sure_sync_entries_are_not_treated_as_duplicates(self):
        existing = [_manual_entry(
            id="ours", source="sure-sync", external_id="FITID-other"
        )]
        api_client, _ = _run(existing, check_duplicates=True)
        api_client.create_transaction.assert_called_once()

    def test_dry_run_sends_nothing(self):
        api_client, update = _run(
            [_manual_entry()], check_duplicates=True, dry_run=True
        )
        api_client.create_transaction.assert_not_called()
        update.assert_not_called()


class AccountModelTests(unittest.TestCase):
    def test_check_duplicates_defaults_to_true(self):
        account = Account(
            sure_account_id="s",
            bank_name="B",
            account_id="a",
            account_name="N",
        )
        self.assertTrue(account.check_duplicates)
        self.assertFalse(account.check_duplicates_ignore_name)


if __name__ == "__main__":
    unittest.main()
