from datetime import datetime, timezone

from sqlmodel import Field, SQLModel


class PendingAccount(SQLModel, table=True):
    """An account seen in an imported file that has no mapping yet."""

    __tablename__ = "pending_account"

    account_ref: str = Field(primary_key=True)
    bank_id: str | None = None
    account_id: str
    institution_org: str | None = None
    institution_fid: str | None = None
    account_type: str | None = None
    currency: str | None = None
    file_count: int = 1
    first_seen: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc)
    )
    last_seen: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc)
    )
