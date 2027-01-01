import io
import re

from ofxparse import OfxParser as OfxLibParser


_LEDGER_BALANCE_BLOCK = re.compile(
    rb"(?is)<LEDGERBAL\b[^>]*>.*?"
    rb"(?:</LEDGERBAL\s*>|(?=<AVAILBAL\b)|(?=</STMTRS\s*>))"
)


def _clean(value):
    text = str(value).strip() if value is not None else ""
    return text or None


class OfxParser:
    @staticmethod
    def _load(file_path):
        try:
            with open(file_path, "rb") as source_file:
                return OfxLibParser.parse(source_file)
        except Exception as original_error:
            try:
                with open(file_path, "rb") as source_file:
                    contents = source_file.read()
            except OSError:
                raise original_error
            contents, removed_blocks = _LEDGER_BALANCE_BLOCK.subn(
                b"",
                contents,
            )
            if not removed_blocks:
                raise original_error
            try:
                return OfxLibParser.parse(io.BytesIO(contents))
            except Exception:
                raise original_error

    def parse_accounts(self, file_path):
        """Return metadata for every account in the file, including
        accounts that have no transactions."""
        ofx = self._load(file_path)
        accounts = []
        for account in ofx.accounts:
            institution = getattr(account, "institution", None)
            statement = getattr(account, "statement", None)
            currency = _clean(getattr(statement, "currency", None))
            accounts.append({
                "bank_id": _clean(getattr(account, "routing_number", None)),
                "account_id": _clean(getattr(account, "account_id", None)),
                "institution_org": _clean(
                    getattr(institution, "organization", None)
                ),
                "institution_fid": _clean(getattr(institution, "fid", None)),
                "account_type": _clean(
                    getattr(account, "account_type", None)
                ),
                "currency": currency.upper() if currency else None,
            })
        return accounts

    def parse(self, file_path):
        ofx = self._load(file_path)

        data = []
        for account in ofx.accounts:
            statement = account.statement
            balance_saved = False
            for transaction in account.statement.transactions:
                parsed_transaction = {
                    "bank_id":account.routing_number,
                    "account_id": account.account_id,
                    "transaction_id": transaction.id,
                    # TRNTYPE varies by bank (DEP, XFER, PAYMENT, ...);
                    # the TRNAMT sign is the authoritative direction.
                    "type": "credit" if transaction.amount > 0 else "debit",
                    "date": transaction.date,
                    "amount": transaction.amount,
                    "description": transaction.memo,
                    "payee": getattr(transaction, "payee", None),
                    "is_pending": (
                        str(getattr(transaction, "status", "")).lower()
                        == "pending"
                    ),
                    "currency": account.statement.currency
                }
                balance = getattr(statement, "balance", None)
                balance_date = getattr(statement, "balance_date", None)
                if (
                    not balance_saved
                    and balance is not None
                    and balance_date is not None
                ):
                    parsed_transaction["account_balance"] = balance
                    parsed_transaction["balance_as_of"] = balance_date
                    balance_saved = True
                data.append(parsed_transaction)
        return data
