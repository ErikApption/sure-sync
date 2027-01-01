import unittest
from datetime import date
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, select

from core.models.account import Account
from core.models.account_balance import AccountBalance
from core.models.account_sync import AccountSync
from core.models.transaction_db import Transaction
from core.services import account_service


def _transaction(ref, fingerprint):
    return Transaction(
        account_ref=ref,
        source_format="qfx",
        fingerprint=fingerprint,
        date="2026-01-01",
        description="Coffee",
        amount="-1.00",
        currency="USD",
        delivery_mode="push",
    )


class ResetAccountTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        patcher = patch.object(account_service, "engine", self.engine)
        patcher.start()
        self.addCleanup(patcher.stop)
        account = Account(
            sure_account_id="s1",
            bank_name="Bank",
            account_id="1234",
            account_name="Main",
            bank_id="b1",
        )
        patcher = patch.object(
            account_service, "load_accounts", return_value=[account]
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        with Session(self.engine) as session:
            for ref in ("b1:1234", "b1:other"):
                session.add(_transaction(ref, f"fp-{ref}"))
                session.add(AccountSync(account_ref=ref))
                session.add(
                    AccountBalance(
                        account_ref=ref, amount="5", as_of=date(2026, 1, 1)
                    )
                )
            session.commit()

    def test_reset_removes_only_the_given_account(self):
        self.assertEqual(account_service.reset_account("b1:1234"), 1)
        with Session(self.engine) as session:
            for model in (Transaction, AccountSync, AccountBalance):
                refs = [r.account_ref for r in session.exec(select(model))]
                self.assertEqual(refs, ["b1:other"])

    def test_reset_unknown_account_returns_none(self):
        self.assertIsNone(account_service.reset_account("nope:1"))


if __name__ == "__main__":
    unittest.main()
