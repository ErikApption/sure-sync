import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from core.models.account import Account
from core.models.creation_result import CreationResult
from worker.processors.ofx_processor import OFXProcessor


def _run(file_name, file_currency, ignore, account_currency="AUD"):
    account = Account(
        sure_account_id="sure-1",
        bank_name="Bank",
        bank_id="bank",
        account_id="acc",
        account_name="Everyday",
        ignore_ofx_currency=ignore,
    )
    parser = Mock()
    parser.parse.return_value = [{
        "bank_id": "bank",
        "account_id": "acc",
        "transaction_id": "t1",
        "date": "2026-01-05",
        "amount": 10.0,
        "description": "Coffee",
        "currency": file_currency,
        "type": "debit",
    }]
    api_client = Mock()
    api_client.get_accounts.return_value = [
        {"id": "sure-1", "currency": account_currency}
    ]
    api_client.get_transactions_by_date.return_value = []
    api_client.find_unclaimed_transaction_id.return_value = None
    api_client.create_transaction.return_value = CreationResult(True, False)
    stored = []

    def store(**values):
        stored.append(values)
        return SimpleNamespace(
            id=1,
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
    )
    with (
        patch("worker.processors.ofx_processor.store_imported_transaction", side_effect=store),
        patch("worker.processors.ofx_processor.get_claimed_external_ids", return_value=set()),
        patch("worker.processors.ofx_processor.update_delivery_result"),
        patch("worker.processors.ofx_processor.upsert_account_sync"),
        patch("worker.processors.ofx_processor.move"),
        patch("worker.processors.ofx_processor.archive_file", return_value="x"),
        patch("worker.processors.ofx_processor.log"),
    ):
        processor.process(file_name)
    sent = api_client.create_transaction.call_args.kwargs["transaction"]
    return stored[0], sent


class OfxCurrencyTests(unittest.TestCase):
    def test_missing_currency_uses_account_currency(self):
        stored, sent = _run("a.ofx", None, ignore=False)
        self.assertEqual(stored["currency"], "AUD")
        self.assertEqual(sent.currency, "AUD")

    def test_file_currency_is_kept_by_default(self):
        stored, sent = _run("a.ofx", "USD", ignore=False)
        self.assertEqual(stored["currency"], "USD")
        self.assertEqual(sent.currency, "USD")

    def test_ignore_option_replaces_ofx_and_qfx_currency(self):
        for name in ("a.ofx", "a.qfx"):
            stored, sent = _run(name, "USD", ignore=True)
            self.assertEqual(stored["currency"], "AUD")
            self.assertEqual(sent.currency, "AUD")

    def test_ignore_option_does_not_affect_csv(self):
        stored, sent = _run("a.csv", "USD", ignore=True)
        self.assertEqual(stored["currency"], "USD")
        self.assertEqual(sent.currency, "USD")

    def test_fingerprint_does_not_depend_on_ignore_option(self):
        kept, _ = _run("a.ofx", "USD", ignore=False)
        ignored, _ = _run("a.ofx", "USD", ignore=True)
        self.assertEqual(kept["fingerprint"], ignored["fingerprint"])
