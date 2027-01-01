import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel

from core import account_config
from core.models.account import Account
from core.services import pending_account_service
from worker import main as worker_main
from worker.parsers.parser import Parser
from worker.processors import ofx_processor
from worker.processors.ofx_processor import OFXProcessor


def _statement(bank_id, account_id, fitid):
    return (
        "<STMTTRNRS><TRNUID>1<STATUS><CODE>0<SEVERITY>INFO</STATUS>"
        f"<STMTRS><CURDEF>USD<BANKACCTFROM><BANKID>{bank_id}"
        f"<ACCTID>{account_id}<ACCTTYPE>CHECKING</BANKACCTFROM>"
        "<BANKTRANLIST><DTSTART>20261208120000<DTEND>20261209120000"
        "<STMTTRN><TRNTYPE>DEBIT<DTPOSTED>20261208120000<TRNAMT>-1.25"
        f"<FITID>{fitid}<NAME>Coffee</STMTTRN></BANKTRANLIST>"
        "</STMTRS></STMTTRNRS>"
    )


def qfx(*accounts):
    statements = "".join(
        _statement(bank_id, account_id, f"tx-{index}")
        for index, (bank_id, account_id) in enumerate(accounts)
    )
    return (
        "OFXHEADER:100\nDATA:OFXSGML\nVERSION:102\nSECURITY:NONE\n"
        "ENCODING:USASCII\nCHARSET:1252\nCOMPRESSION:NONE\n"
        "OLDFILEUID:NONE\nNEWFILEUID:NONE\n<OFX>"
        "<SIGNONMSGSRSV1><SONRS><STATUS><CODE>0<SEVERITY>INFO</STATUS>"
        "<DTSERVER>20261209120000<LANGUAGE>ENG"
        "<FI><ORG>Example Bank<FID>4321</FI></SONRS></SIGNONMSGSRSV1>"
        f"<BANKMSGSRSV1>{statements}</BANKMSGSRSV1></OFX>"
    )


def simplefin_account(bank_id, account_id):
    return Account(
        bank_name="Example Bank",
        bank_id=bank_id,
        account_id=account_id,
        account_name="Checking",
        delivery_mode="simplefin",
    )


class PendingAccountFlowTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = self.directory.name
        self.consume = os.path.join(root, "consume")
        self.processed = os.path.join(self.consume, "processed")
        self.failed = os.path.join(self.consume, "failed")
        self.pending = os.path.join(self.consume, "pending")
        self.data = os.path.join(root, "data")
        for path in (self.consume, self.data):
            os.makedirs(path)

        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)

        self.mapped_accounts = []
        self.store = Mock(side_effect=self._store)
        patches = [
            patch.object(pending_account_service, "engine", self.engine),
            patch.object(
                pending_account_service,
                "load_accounts",
                side_effect=lambda: list(self.mapped_accounts),
            ),
            patch.object(ofx_processor, "PROCESSED_DIR", self.processed),
            patch.object(ofx_processor, "FAILED_DIR", self.failed),
            patch.object(ofx_processor, "PENDING_DIR", self.pending),
            patch.object(ofx_processor, "DATA_PATH", self.data),
            patch.object(
                ofx_processor,
                "store_imported_transaction",
                self.store,
            ),
            patch.object(ofx_processor, "upsert_account_sync"),
            patch.object(ofx_processor, "save_bank_balance"),
            patch.object(ofx_processor, "log"),
        ]
        self.log_mock = None
        for item in patches:
            started = item.start()
            self.addCleanup(item.stop)
            if item.attribute == "log":
                self.log_mock = started

        self.stats = Mock()
        self.processor = OFXProcessor(
            parser=Parser(),
            api_client=None,
            valid_mappings={},
            stats=self.stats,
        )

    @staticmethod
    def _store(**values):
        return SimpleNamespace(
            id=1,
            delivery_mode=values["delivery_mode"],
            delivery_status="pending",
            date=values["date"],
            amount=values["amount"],
            currency=values["currency"],
            description=values["description"],
        ), True

    def _write(self, name, *accounts, directory=None):
        directory = directory or self.consume
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, name)
        with open(path, "w", encoding="ascii") as handle:
            handle.write(qfx(*accounts))
        return path

    def _map(self, bank_id, account_id):
        account = simplefin_account(bank_id, account_id)
        self.mapped_accounts.append(account)
        self.processor.valid_mappings[account.account_ref] = account

    def _pending_names(self):
        return sorted(os.listdir(self.pending)) if os.path.isdir(
            self.pending
        ) else []

    def _failed_files(self):
        return [
            name
            for _, _, names in os.walk(self.failed)
            for name in names
        ]

    def test_unmapped_account_holds_file_instead_of_failing(self):
        path = self._write("statement.qfx", ("123", "987654"))

        self.processor.process(path)

        self.assertFalse(os.path.exists(path))
        self.assertEqual(self._pending_names(), ["statement.qfx"])
        self.assertEqual(self._failed_files(), [])
        self.stats.on_failure.assert_not_called()
        self.stats.on_success.assert_not_called()
        self.store.assert_not_called()

        pending = pending_account_service.list_pending_accounts()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0].account_ref, "123:987654")
        self.assertEqual(pending[0].institution_org, "Example Bank")
        self.assertEqual(pending[0].account_type, "CHECKING")
        self.assertEqual(pending[0].currency, "USD")

    def test_file_with_a_mapped_and_unmapped_account_imports_nothing(self):
        self._map("123", "111111")
        path = self._write(
            "statement.qfx",
            ("123", "111111"),
            ("123", "222222"),
        )

        self.processor.process(path)

        self.store.assert_not_called()
        self.assertEqual(self._pending_names(), ["statement.qfx"])
        refs = [
            item.account_ref
            for item in pending_account_service.list_pending_accounts()
        ]
        self.assertEqual(refs, ["123:222222"])

    def test_pending_file_that_is_still_unmapped_is_left_alone(self):
        path = self._write("statement.qfx", ("123", "987654"))
        self.processor.process(path)
        held_path = os.path.join(self.pending, "statement.qfx")

        self.processor.process(held_path)

        self.assertEqual(self._pending_names(), ["statement.qfx"])
        self.assertEqual(
            pending_account_service.list_pending_accounts()[0].file_count,
            1,
        )
        self.stats.on_failure.assert_not_called()

    def test_held_file_is_imported_once_the_account_is_mapped(self):
        path = self._write("statement.qfx", ("123", "987654"))
        self.processor.process(path)
        held_path = os.path.join(self.pending, "statement.qfx")

        self._map("123", "987654")
        self.processor.process(held_path)

        self.assertEqual(self._pending_names(), [])
        self.assertEqual(self._failed_files(), [])
        self.assertEqual(self.store.call_count, 1)
        self.stats.on_success.assert_called_once()
        processed_files = [
            name
            for _, _, names in os.walk(self.processed)
            for name in names
        ]
        self.assertEqual(len(processed_files), 1)
        self.assertEqual(pending_account_service.list_pending_accounts(), [])

    def test_held_files_with_the_same_name_do_not_overwrite(self):
        first = self._write("statement.qfx", ("123", "987654"))
        self.processor.process(first)
        second = self._write("statement.qfx", ("123", "987654"))

        self.processor.process(second)

        self.assertEqual(
            self._pending_names(),
            ["statement-1.qfx", "statement.qfx"],
        )
        self.assertEqual(
            pending_account_service.list_pending_accounts()[0].file_count,
            2,
        )

    def test_invalid_mapping_still_fails_the_file(self):
        self.processor.invalid_refs = {"123:987654"}
        path = self._write("statement.qfx", ("123", "987654"))

        self.processor.process(path)

        self.assertEqual(self._pending_names(), [])
        self.assertEqual(len(self._failed_files()), 1)
        self.stats.on_failure.assert_called_once()
        self.assertEqual(pending_account_service.list_pending_accounts(), [])

    def test_dry_run_leaves_file_and_creates_no_pending_account(self):
        self.processor.dry_run = True
        path = self._write("statement.qfx", ("123", "987654"))

        self.processor.process(path)

        self.assertTrue(os.path.exists(path))
        self.assertEqual(self._pending_names(), [])
        self.assertEqual(pending_account_service.list_pending_accounts(), [])

    def test_csv_with_an_unmapped_account_still_fails(self):
        parser = Mock()
        parser.parse.return_value = [{
            "bank_id": "123",
            "account_id": "987654",
            "date": "2026-12-07",
        }]
        processor = OFXProcessor(
            parser=parser,
            api_client=None,
            valid_mappings={},
            stats=self.stats,
        )
        path = os.path.join(self.consume, "statement.csv")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("a,b\n")

        processor.process(path)

        self.assertEqual(self._pending_names(), [])
        self.assertEqual(len(self._failed_files()), 1)

    def test_logs_do_not_contain_raw_account_identifiers(self):
        path = self._write("statement.qfx", ("123456", "987654321"))

        self.processor.process(path)

        output = " ".join(
            str(call.args[0]) for call in self.log_mock.call_args_list
        )
        self.assertIn("xxx3456:xxx4321", output)
        self.assertNotIn("987654321", output)
        self.assertNotIn("123456", output)


class MappingReloadTests(unittest.TestCase):
    def test_mappings_reload_only_when_config_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = os.path.join(directory, "config.yml")
            with open(config_path, "w", encoding="utf-8") as handle:
                handle.write("accounts: []\n")
            with patch.object(account_config, "CONFIG_PATH", config_path):
                processor = OFXProcessor(
                    parser=Mock(),
                    api_client=None,
                    valid_mappings={},
                    stats=Mock(),
                )
                account = simplefin_account("123", "987654")
                with (
                    patch.object(
                        processor,
                        "_load_valid_mappings",
                        return_value={account.account_ref: account},
                    ) as load,
                    patch.object(ofx_processor, "log"),
                ):
                    self.assertFalse(
                        processor.reload_mappings_if_config_changed()
                    )
                    load.assert_not_called()

                    with open(config_path, "a", encoding="utf-8") as handle:
                        handle.write("# changed\n")
                    os.utime(config_path, ns=(1, 2_000_000_000))

                    self.assertTrue(processor.config_changed())
                    self.assertTrue(
                        processor.reload_mappings_if_config_changed()
                    )
                    self.assertEqual(
                        list(processor.valid_mappings),
                        [account.account_ref],
                    )
                    self.assertFalse(
                        processor.reload_mappings_if_config_changed()
                    )
                    load.assert_called_once()

    def test_failed_reload_keeps_existing_mappings(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = os.path.join(directory, "config.yml")
            with open(config_path, "w", encoding="utf-8") as handle:
                handle.write("accounts: []\n")
            with patch.object(account_config, "CONFIG_PATH", config_path):
                existing = {"123:1": object()}
                processor = OFXProcessor(
                    parser=Mock(),
                    api_client=None,
                    valid_mappings=existing,
                    stats=Mock(),
                )
                os.utime(config_path, ns=(1, 2_000_000_000))
                with (
                    patch.object(
                        processor,
                        "_load_valid_mappings",
                        side_effect=RuntimeError("api down"),
                    ),
                    patch.object(ofx_processor, "log"),
                ):
                    self.assertFalse(
                        processor.reload_mappings_if_config_changed()
                    )

                self.assertIs(processor.valid_mappings, existing)
                self.assertTrue(processor.config_changed())


class WorkerPendingScanTests(unittest.TestCase):
    def test_scan_processes_only_ofx_and_qfx_files(self):
        with tempfile.TemporaryDirectory() as directory:
            for name in ("a.qfx", "b.OFX", "c.csv", ".hidden.qfx"):
                with open(os.path.join(directory, name), "w") as handle:
                    handle.write("x")
            os.makedirs(os.path.join(directory, "folder.qfx"))
            process = Mock()

            count = worker_main._scan_pending_files(process, directory)

        self.assertEqual(count, 2)
        self.assertEqual(
            [call.args[0] for call in process.call_args_list],
            [
                os.path.join(directory, "a.qfx"),
                os.path.join(directory, "b.OFX"),
            ],
        )

    def test_scan_of_missing_directory_does_nothing(self):
        process = Mock()

        self.assertEqual(
            worker_main._scan_pending_files(process, "/nonexistent/pending"),
            0,
        )
        process.assert_not_called()

    def test_held_files_are_rescanned_after_a_mapping_reload(self):
        processor = Mock()
        processor.take_mappings_reloaded.return_value = True
        process = Mock()

        with (
            patch.object(worker_main, "_scan_pending_files") as scan,
            patch.object(worker_main, "log"),
        ):
            result = worker_main._reprocess_pending_if_config_changed(
                processor,
                process,
            )

        self.assertTrue(result)
        processor.reload_mappings_if_config_changed.assert_called_once()
        scan.assert_called_once_with(process)

    def test_held_files_are_not_rescanned_without_a_reload(self):
        processor = Mock()
        processor.take_mappings_reloaded.return_value = False

        with patch.object(worker_main, "_scan_pending_files") as scan:
            result = worker_main._reprocess_pending_if_config_changed(
                processor,
                Mock(),
            )

        self.assertFalse(result)
        scan.assert_not_called()


class LazyApiClientTests(unittest.TestCase):
    def test_reload_creates_api_client_for_a_new_push_mapping(self):
        push_account = Account(
            bank_name="Example Bank",
            bank_id="123",
            account_id="987654",
            account_name="Checking",
            sure_account_id="sure-1",
        )
        client = Mock()
        client.get_accounts.return_value = [{"id": "sure-1"}]
        factory = Mock(return_value=client)
        processor = OFXProcessor(
            parser=Mock(),
            api_client=None,
            valid_mappings={},
            stats=Mock(),
            api_client_factory=factory,
        )

        with (
            patch.object(
                ofx_processor,
                "get_accounts",
                return_value=[push_account],
            ),
            patch.object(ofx_processor, "log"),
        ):
            mappings = processor._load_valid_mappings()

        self.assertEqual(list(mappings), ["123:987654"])
        self.assertIs(processor.api_client, client)
        self.assertEqual(processor.invalid_refs, set())

    def test_push_mapping_is_invalid_when_no_api_client_is_available(self):
        push_account = Account(
            bank_name="Example Bank",
            bank_id="123",
            account_id="987654",
            account_name="Checking",
            sure_account_id="sure-1",
        )
        processor = OFXProcessor(
            parser=Mock(),
            api_client=None,
            valid_mappings={},
            stats=Mock(),
            api_client_factory=Mock(return_value=None),
        )

        with (
            patch.object(
                ofx_processor,
                "get_accounts",
                return_value=[push_account],
            ),
            patch.object(ofx_processor, "log"),
        ):
            mappings = processor._load_valid_mappings()

        self.assertEqual(mappings, {})
        self.assertEqual(processor.invalid_refs, {"123:987654"})


if __name__ == "__main__":
    unittest.main()
