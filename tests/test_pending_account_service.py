import unittest
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel

from core.models.account import Account
from core.services import pending_account_service as service


def metadata(**overrides):
    values = {
        "bank_id": "123",
        "account_id": "987654",
        "institution_org": "Example Bank",
        "institution_fid": "4321",
        "account_type": "CHECKING",
        "currency": "USD",
    }
    values.update(overrides)
    return values


class PendingAccountServiceTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        engine_patch = patch.object(service, "engine", self.engine)
        engine_patch.start()
        self.addCleanup(engine_patch.stop)
        self.mapped_accounts = []
        accounts_patch = patch.object(
            service,
            "load_accounts",
            side_effect=lambda: list(self.mapped_accounts),
        )
        accounts_patch.start()
        self.addCleanup(accounts_patch.stop)

    def test_upsert_creates_pending_account(self):
        pending = service.upsert_pending_account(metadata())

        self.assertEqual(pending.account_ref, "123:987654")
        self.assertEqual(pending.institution_org, "Example Bank")
        self.assertEqual(pending.file_count, 1)
        self.assertEqual(len(service.list_pending_accounts()), 1)

    def test_upsert_is_idempotent_per_account(self):
        service.upsert_pending_account(metadata())
        service.upsert_pending_account(metadata(institution_org=None))

        pending = service.list_pending_accounts()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0].file_count, 2)
        self.assertEqual(pending[0].institution_org, "Example Bank")

    def test_upsert_without_counting_keeps_file_count(self):
        service.upsert_pending_account(metadata())
        service.upsert_pending_account(metadata(), count_file=False)

        self.assertEqual(service.list_pending_accounts()[0].file_count, 1)

    def test_empty_bank_id_is_stored_as_none(self):
        pending = service.upsert_pending_account(metadata(bank_id=""))

        self.assertIsNone(pending.bank_id)
        self.assertEqual(pending.account_ref, ":987654")

    def test_mapped_accounts_are_not_listed(self):
        service.upsert_pending_account(metadata())
        self.mapped_accounts.append(Account(
            bank_name="Example Bank",
            bank_id="123",
            account_id="987654",
            account_name="Checking",
            sure_account_id="sure-1",
        ))

        self.assertEqual(service.list_pending_accounts(), [])

    def test_delete_pending_account(self):
        service.upsert_pending_account(metadata())

        self.assertTrue(service.delete_pending_account("123:987654"))
        self.assertFalse(service.delete_pending_account("123:987654"))
        self.assertEqual(service.list_pending_accounts(), [])

    def test_suggested_defaults(self):
        pending = service.upsert_pending_account(metadata())

        self.assertEqual(
            service.suggest_account_defaults(pending),
            {
                "bank_name": "Example Bank",
                "account_name": "Example Bank Checking ...7654",
            },
        )

    def test_suggested_defaults_without_institution(self):
        pending = service.upsert_pending_account(metadata(
            institution_org=None,
            account_type=None,
        ))

        self.assertEqual(
            service.suggest_account_defaults(pending),
            {"bank_name": "Unknown bank", "account_name": "Account ...7654"},
        )


if __name__ == "__main__":
    unittest.main()
