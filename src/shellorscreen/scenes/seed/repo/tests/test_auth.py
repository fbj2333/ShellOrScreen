from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from app.auth import MAX_FAILED_LOGINS, register_failed_login, reset_link_valid


def test_fresh_reset_link_is_valid():
    assert reset_link_valid(datetime.now(timezone.utc) - timedelta(minutes=1))


def test_old_reset_link_is_invalid():
    assert not reset_link_valid(datetime.now(timezone.utc) - timedelta(hours=2))


def test_account_locks_after_max_failed_logins():
    user = SimpleNamespace(failed_logins=0, locked=False)
    for _ in range(MAX_FAILED_LOGINS):
        register_failed_login(user)
    assert user.locked
