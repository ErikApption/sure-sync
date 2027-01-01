import unittest
from types import SimpleNamespace
from unittest.mock import patch

from starlette.requests import Request

from web.app import accounts as accounts_page
from web.app import home


def _request(path):
    return Request({
        "type": "http",
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "headers": [],
        "server": ("testserver", 80),
        "client": ("testclient", 123),
    })


def _pending(**overrides):
    values = {
        "account_ref": "123:987654",
        "bank_id": "123",
        "account_id": "987654",
        "institution_org": "Example Bank",
        "institution_fid": "4321",
        "account_type": "CHECKING",
        "currency": "USD",
        "file_count": 2,
    }
    values.update(overrides)
    pending = SimpleNamespace(**values)
    pending.model_dump = lambda mode=None: dict(values)
    return pending


def _render(page, path, pending):
    with (
        patch("web.app._fetch_sure_accounts", return_value=([], None)),
        patch("web.app.get_accounts", return_value=[]),
        patch("web.app.list_pending_accounts", return_value=pending),
    ):
        return page(_request(path)).body.decode("utf-8")


class PendingAccountsPageTests(unittest.TestCase):
    def test_accounts_page_lists_pending_accounts_with_setup_button(self):
        html = _render(accounts_page, "/settings/accounts", [_pending()])

        self.assertIn('id="pendingAccounts"', html)
        self.assertIn("Pending accounts", html)
        self.assertIn("Example Bank Checking ...7654", html)
        self.assertIn("2 files waiting", html)
        self.assertIn("data-setup-pending=", html)
        self.assertIn("Set up", html)
        self.assertIn("Acc •••• 7654", html)

    def test_pending_account_data_is_escaped_in_the_page(self):
        pending = _pending(institution_org="<script>alert(1)</script>")

        html = _render(accounts_page, "/settings/accounts", [pending])

        self.assertNotIn("<script>alert(1)</script>", html)

    def test_accounts_page_omits_pending_section_when_none_wait(self):
        html = _render(accounts_page, "/settings/accounts", [])

        self.assertNotIn('id="pendingAccounts"', html)
        self.assertNotIn("data-setup-pending", html)

    def test_accounts_page_still_renders_if_pending_lookup_fails(self):
        with (
            patch("web.app._fetch_sure_accounts", return_value=([], None)),
            patch("web.app.get_accounts", return_value=[]),
            patch(
                "web.app.list_pending_accounts",
                side_effect=RuntimeError("database unavailable"),
            ),
        ):
            html = accounts_page(
                _request("/settings/accounts")
            ).body.decode("utf-8")

        self.assertNotIn('id="pendingAccounts"', html)
        self.assertIn("Add Account", html)

    def test_dashboard_banner_counts_pending_accounts(self):
        html = _render(
            home,
            "/",
            [_pending(), _pending(account_ref=":2", account_id="2")],
        )

        self.assertIn('id="pending-accounts-banner"', html)
        self.assertIn("2", html.split('id="pending-accounts-banner"')[1][:200])
        self.assertIn('href="/settings/accounts"', html)

    def test_dashboard_banner_is_hidden_when_nothing_waits(self):
        html = _render(home, "/", [])

        self.assertNotIn("pending-accounts-banner", html)


if __name__ == "__main__":
    unittest.main()
