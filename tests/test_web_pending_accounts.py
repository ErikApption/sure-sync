import asyncio
import unittest
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel

from core.models.account import Account
from core.services import pending_account_service as service
from web.routes import api as web_api


def metadata():
    return {
        "bank_id": "123",
        "account_id": "987654",
        "institution_org": "Example Bank",
        "institution_fid": "4321",
        "account_type": "CHECKING",
        "currency": "USD",
    }


class WebPendingAccountTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        self.mapped_accounts = []
        for item in (
            patch.object(service, "engine", self.engine),
            patch.object(
                service,
                "load_accounts",
                side_effect=lambda: list(self.mapped_accounts),
            ),
        ):
            item.start()
            self.addCleanup(item.stop)

    def _account(self):
        return Account(
            bank_name="Example Bank",
            bank_id="123",
            account_id="987654",
            account_name="Checking",
            sure_account_id="sure-1",
        )

    def test_lists_pending_accounts_with_suggested_defaults(self):
        service.upsert_pending_account(metadata())

        result = asyncio.run(web_api.get_pending_accounts())

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["account_ref"], "123:987654")
        self.assertEqual(result[0]["bank_id"], "123")
        self.assertEqual(result[0]["account_id"], "987654")
        self.assertEqual(result[0]["institution_org"], "Example Bank")
        self.assertEqual(result[0]["account_type"], "CHECKING")
        self.assertEqual(
            result[0]["suggested"],
            {
                "bank_name": "Example Bank",
                "account_name": "Example Bank Checking ...7654",
            },
        )

    def test_lists_nothing_when_no_accounts_are_pending(self):
        self.assertEqual(asyncio.run(web_api.get_pending_accounts()), [])

    def test_mapped_accounts_are_not_listed(self):
        service.upsert_pending_account(metadata())
        self.mapped_accounts.append(self._account())

        self.assertEqual(asyncio.run(web_api.get_pending_accounts()), [])

    def test_creating_the_mapping_clears_the_pending_account(self):
        service.upsert_pending_account(metadata())

        with (
            patch.object(web_api, "create_account"),
            patch.object(
                web_api,
                "delete_pending_account",
                side_effect=service.delete_pending_account,
            ) as delete_pending,
        ):
            result = asyncio.run(web_api.create_accounts(self._account()))

        self.assertTrue(result["success"])
        delete_pending.assert_called_once_with("123:987654")
        self.assertEqual(service.list_pending_accounts(), [])

    def test_failed_pending_cleanup_does_not_fail_account_creation(self):
        with (
            patch.object(web_api, "create_account"),
            patch.object(
                web_api,
                "delete_pending_account",
                side_effect=RuntimeError("database locked"),
            ),
        ):
            result = asyncio.run(web_api.create_accounts(self._account()))

        self.assertTrue(result["success"])

    def test_duplicate_mapping_keeps_the_pending_account(self):
        service.upsert_pending_account(metadata())

        with (
            patch.object(
                web_api,
                "create_account",
                side_effect=web_api.DuplicateAccountMapping("exists"),
            ),
            patch.object(web_api, "delete_pending_account") as delete_pending,
        ):
            with self.assertRaises(web_api.HTTPException) as context:
                asyncio.run(web_api.create_accounts(self._account()))

        self.assertEqual(context.exception.status_code, 409)
        delete_pending.assert_not_called()


if __name__ == "__main__":
    unittest.main()
