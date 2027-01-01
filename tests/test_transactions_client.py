import unittest
from unittest.mock import Mock, patch

from core.clients.transactions_client import TransactionsClient
from core.models.transaction import Transaction


class TransactionsClientTests(unittest.TestCase):
    def setUp(self):
        self.base = Mock()
        self.client = TransactionsClient(self.base)
        self.transaction = Transaction(
            account_id="sure-account",
            date="2026-06-01",
            amount=-12.50,
            name="Coffee",
            currency="AUD",
            nature="expense",
        )

    def test_duplicate_matches_same_day_amount_and_normalized_name(self):
        existing_transactions = [
            {
                "id": "claimed-id",
                "account_id": "sure-account",
                "date": "2026-06-01",
                "amount": "12.50",
                "name": "Coffee",
                "currency": "AUD",
            },
            {
                "id": "available-id",
                "account_id": "sure-account",
                "date": "2026-06-01",
                "amount": "12.5",
                "name": "  coffee ",
                "currency": "aud",
            },
        ]
        match_id = self.client.find_duplicate_match_id(
            self.transaction,
            existing_transactions,
            {"claimed-id"},
            "sure-sync",
        )
        self.assertEqual(match_id, "available-id")
    def test_duplicate_requires_the_same_name_unless_ignored(self):
        existing = {
            "id": "manual-id",
            "account_id": "sure-account",
            "date": "2026-06-01",
            "amount": "12.50",
            "name": "Morning latte",
            "currency": "AUD",
        }
        self.assertIsNone(
            self.client.find_duplicate_match_id(
                self.transaction, [existing], set(), "sure-sync"
            )
        )
        self.assertEqual(
            self.client.find_duplicate_match_id(
                self.transaction,
                [existing],
                set(),
                "sure-sync",
                ignore_name=True,
            ),
            "manual-id",
        )
    def test_duplicate_ignores_other_date_amount_and_currency(self):
        existing = {
            "id": "different-transaction",
            "account_id": "sure-account",
            "date": "2026-06-01",
            "amount": "12.50",
            "currency": "AUD",
        }
        for field, value in (
            ("date", "2026-06-02"),
            ("amount", "12.51"),
            ("currency", "USD"),
        ):
            candidate = {**existing, field: value}
            self.assertIsNone(
                self.client.find_duplicate_match_id(
                    self.transaction,
                    [candidate],
                    set(),
                    "sure-sync",
                ),
                field,
            )
    def test_duplicate_skips_transactions_created_by_this_source(self):
        existing = {
            "id": "ours",
            "account_id": "sure-account",
            "date": "2026-06-01",
            "amount": "12.50",
            "name": "Coffee",
            "currency": "AUD",
            "source": "sure-sync",
            "external_id": "other-fitid",
        }
        self.assertIsNone(
            self.client.find_duplicate_match_id(
                self.transaction,
                [existing],
                set(),
                "sure-sync",
            )
        )
        existing["source"] = "plaid"
        self.assertEqual(
            self.client.find_duplicate_match_id(
                self.transaction,
                [existing],
                set(),
                "sure-sync",
            ),
            "ours",
        )
    def test_duplicate_matches_income_sign(self):
        income = Transaction(
            account_id="sure-account",
            date="2026-06-01",
            amount=100,
            name="Pay",
            currency="AUD",
            nature="income",
        )
        existing = {
            "id": "pay-id",
            "date": "2026-06-01",
            "amount": "-100.00",
            "name": "Pay",
            "currency": "AUD",
        }
        self.assertEqual(
            self.client.find_duplicate_match_id(
                income, [existing], set(), "sure-sync"
            ),
            "pay-id",
        )
    def test_exact_match_uses_source_and_external_id(self):
        existing = [
            {"id": "manual", "source": "plaid", "external_id": "fitid-1"},
            {"id": "ours", "source": "sure-sync", "external_id": "fitid-1"},
        ]
        self.assertEqual(
            self.client.find_exact_match_id(
                existing, ["old-fingerprint", "fitid-1"], "sure-sync"
            ),
            "ours",
        )
        self.assertIsNone(
            self.client.find_exact_match_id(existing, ["fitid-2"], "sure-sync")
        )
    def test_create_sends_external_idempotency_key_without_preflight_query(self):
        transaction = Transaction(
            account_id="sure-account",
            date="2026-06-01",
            amount=-12.50,
            name="Coffee",
            currency="AUD",
            nature="expense",
            external_id="v1:transaction-fingerprint",
            source="sure-sync",
        )
        self.base.post.return_value = {"transaction": {"id": "created-id"}}

        with patch("core.clients.transactions_client.log"):
            result = self.client.create(transaction)

        self.base.post.assert_called_once_with(
            "/transactions",
            json={"transaction": transaction.to_json()},
        )
        self.base.get.assert_not_called()
        self.assertEqual(result.external_id, "created-id")
        self.assertEqual(
            transaction.to_json()["external_id"],
            "v1:transaction-fingerprint",
        )
        self.assertEqual(transaction.to_json()["source"], "sure-sync")


if __name__ == "__main__":
    unittest.main()
