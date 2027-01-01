from datetime import datetime, timezone

from sqlmodel import Session, select

from core.account_config import account_ref, load_accounts
from core.db import engine
from core.models.pending_account import PendingAccount

_UPDATABLE_FIELDS = (
    "institution_org",
    "institution_fid",
    "account_type",
    "currency",
)


def upsert_pending_account(metadata, count_file=True):
    """Record an unmapped account.

    ``metadata`` is one item from ``OfxParser.parse_accounts``. When
    ``count_file`` is false the file counter is left alone, which is used
    when a file already held in pending/ is checked again.
    """
    bank_id = metadata.get("bank_id") or None
    account_id = metadata.get("account_id")
    ref = account_ref(bank_id, account_id)
    now = datetime.now(timezone.utc)

    with Session(engine) as session:
        pending = session.get(PendingAccount, ref)
        if pending is None:
            pending = PendingAccount(
                account_ref=ref,
                bank_id=bank_id,
                account_id=account_id,
                file_count=1 if count_file else 0,
                first_seen=now,
                last_seen=now,
                **{
                    field: metadata.get(field)
                    for field in _UPDATABLE_FIELDS
                },
            )
        else:
            for field in _UPDATABLE_FIELDS:
                value = metadata.get(field)
                if value:
                    setattr(pending, field, value)
            if count_file:
                pending.file_count += 1
            pending.last_seen = now
        session.add(pending)
        session.commit()
        session.refresh(pending)
        return pending


def list_pending_accounts():
    """Pending accounts that still have no mapping, oldest first."""
    mapped_refs = {
        account_ref(account.bank_id, account.account_id)
        for account in load_accounts()
    }
    with Session(engine) as session:
        pending = session.exec(
            select(PendingAccount).order_by(PendingAccount.first_seen)
        ).all()
    return [item for item in pending if item.account_ref not in mapped_refs]


def delete_pending_account(ref):
    with Session(engine) as session:
        pending = session.get(PendingAccount, ref)
        if pending is None:
            return False
        session.delete(pending)
        session.commit()
        return True


def suggest_account_defaults(pending):
    """Editable defaults for the mapping form."""
    organization = pending.institution_org or ""
    account_type = (pending.account_type or "").replace("_", " ").title()
    tail = pending.account_id[-4:] if pending.account_id else ""
    parts = [part for part in (organization, account_type) if part]
    name = " ".join(parts) or "Account"
    if tail:
        name = f"{name} ...{tail}"
    return {
        "bank_name": organization or "Unknown bank",
        "account_name": name,
    }
