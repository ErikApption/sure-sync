"""New-account workflow, end to end.

A file with an unknown account is held, the account appears in the pending
list, saving a mapping through the API clears it, and the worker then
imports the held file and delivers it to Sure.
"""
import asyncio
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, select

from core import account_config
from core.models.account import Account
from core.models.creation_result import CreationResult
from core.models.transaction_db import Transaction
from core.services import (
    account_service,
    balance_service,
    pending_account_service,
    transaction_service,
)
from web.routes import api as web_api
from worker import main as worker_main
from worker.parsers.parser import Parser
from worker.processors import ofx_processor
from worker.processors.ofx_processor import OFXProcessor

from test_pending_account_flow import qfx


class NewAccountWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = self.directory.name
        self.consume = os.path.join(root, "consume")
        self.processed = os.path.join(self.consume, "processed")
        self.failed = os.path.join(self.consume, "failed")
        self.pending = os.path.join(self.consume, "pending")
        self.data = os.path.join(root, "data")
        os.makedirs(self.consume)
        os.makedirs(self.data)
        self.config_path = os.path.join(root, "config.yml")
        with open(self.config_path, "w", encoding="utf-8") as handle:
            handle.write("accounts: []\n")

        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)

        for item in (
            patch.object(account_config, "CONFIG_PATH", self.config_path),
            patch.object(account_service, "engine", self.engine),
            patch.object(balance_service, "engine", self.engine),
            patch.object(transaction_service, "engine", self.engine),
            patch.object(pending_account_service, "engine", self.engine),
            patch.object(ofx_processor, "PROCESSED_DIR", self.processed),
            patch.object(ofx_processor, "FAILED_DIR", self.failed),
            patch.object(ofx_processor, "PENDING_DIR", self.pending),
            patch.object(ofx_processor, "DATA_PATH", self.data),
            patch.object(ofx_processor, "log"),
            patch.object(worker_main, "PENDING_DIR", self.pending),
            patch.object(worker_main, "log"),
        ):
            item.start()
            self.addCleanup(item.stop)

        self.api_client = Mock()
        self.api_client.get_accounts.return_value = [
            {"id": "sure-1", "currency": "USD"}
        ]
        self.api_client.get_transactions_by_date.return_value = []
        self.api_client.find_exact_transaction_id.return_value = None
        self.api_client.find_duplicate_transaction_id.return_value = None
        self.api_client.create_transaction.return_value = CreationResult(
            True,
            False,
        )
        self.stats = Mock()
        # Fresh install: no mappings and no Sure client at startup.
        self.processor = OFXProcessor(
            parser=Parser(),
            api_client=None,
            valid_mappings={},
            stats=self.stats,
            api_client_factory=lambda: self.api_client,
        )

    def _files(self, directory):
        return [
            name
            for _, _, names in os.walk(directory)
            for name in names
        ]

    def test_new_account_is_held_approved_and_imported(self):
        path = os.path.join(self.consume, "statement.qfx")
        with open(path, "w", encoding="ascii") as handle:
            handle.write(qfx(("123", "987654")))

        # 1. The file is held instead of failing.
        self.processor.process(path)

        self.assertEqual(self._files(self.pending), ["statement.qfx"])
        self.assertEqual(self._files(self.failed), [])
        self.api_client.create_transaction.assert_not_called()
        self.stats.on_failure.assert_not_called()

        # 2. The account shows up with suggested defaults.
        pending = asyncio.run(web_api.get_pending_accounts())
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["account_ref"], "123:987654")
        suggested = pending[0]["suggested"]

        # 3. The user saves the mapping from the prefilled form.
        asyncio.run(web_api.create_accounts(Account(
            bank_name=suggested["bank_name"],
            bank_id=pending[0]["bank_id"],
            account_id=pending[0]["account_id"],
            account_name=suggested["account_name"],
            sure_account_id="sure-1",
        )))
        self.assertEqual(asyncio.run(web_api.get_pending_accounts()), [])
        # Make sure the config mtime differs even on coarse filesystems.
        stat = os.stat(self.config_path)
        os.utime(
            self.config_path,
            ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000),
        )

        # 4. The worker notices the change and reprocesses held files.
        reprocessed = worker_main._reprocess_pending_if_config_changed(
            self.processor,
            self.processor.process,
        )

        self.assertTrue(reprocessed)
        self.assertEqual(self._files(self.pending), [])
        self.assertEqual(self._files(self.failed), [])
        self.assertEqual(len(self._files(self.processed)), 1)
        self.stats.on_success.assert_called_once()
        self.stats.on_failure.assert_not_called()
        self.api_client.create_transaction.assert_called_once()
        sent = self.api_client.create_transaction.call_args.kwargs[
            "transaction"
        ]
        self.assertEqual(sent.account_id, "sure-1")

        with Session(self.engine) as session:
            ledger = session.exec(select(Transaction)).all()
        self.assertEqual(len(ledger), 1)
        self.assertEqual(ledger[0].account_ref, "123:987654")
        self.assertEqual(ledger[0].delivery_status, "sent")

    def test_files_stay_held_until_the_mapping_exists(self):
        path = os.path.join(self.consume, "statement.qfx")
        with open(path, "w", encoding="ascii") as handle:
            handle.write(qfx(("123", "987654")))
        self.processor.process(path)

        reprocessed = worker_main._reprocess_pending_if_config_changed(
            self.processor,
            self.processor.process,
        )

        self.assertFalse(reprocessed)
        self.assertEqual(self._files(self.pending), ["statement.qfx"])
        self.api_client.create_transaction.assert_not_called()


if __name__ == "__main__":
    unittest.main()
