from datetime import UTC, datetime, timedelta

import pytest
from app.domain.auth.networks import network_of, parse_address
from app.domain.auth.sessions import (
    csrf_token,
    is_csrf_token,
    is_session_id,
    is_session_valid,
    new_session_id,
    session_digest,
)
from app.domain.auth.usernames import UsernameError, check_new_username, normalize_username

NOW = datetime(2026, 12, 25, 12, tzinfo=UTC)
SECOND = timedelta(seconds=1)


@pytest.mark.parametrize(
    ("text", "network"),
    [
        ("192.0.2.1", "192.0.2.1"),
        ("::ffff:192.0.2.1", "192.0.2.1"),
        ("2001:db8:1:2:3:4:5:6", "2001:db8:1:2::/64"),
        ("2001:db8:1:2:ffff::", "2001:db8:1:2::/64"),
        ("fe80::1%eth0", "fe80::/64"),
        ("caddy", "unknown"),
        ("", "unknown"),
        (None, "unknown"),
    ],
)
def test_ac_wp008_attempts_are_counted_by_address_or_ipv6_network(
    text: str | None, network: str
) -> None:
    assert network_of(parse_address(text)) == network


def test_ac_wp008_an_address_never_keeps_its_interface() -> None:
    assert str(parse_address("fe80::1%eth0")) == "fe80::1"


def test_ac_wp008_a_session_id_has_256_random_bits_and_only_its_digest_is_kept() -> None:
    first, second = new_session_id(), new_session_id()

    assert first != second
    assert is_session_id(first)
    assert len(session_digest(first)) == 32
    assert not any(map(is_session_id, ["", first[:-1], f"{first}a", f"{first[:-1]}\xa0"]))


def test_ac_wp008_the_csrf_token_belongs_to_one_session() -> None:
    mine, other = new_session_id(), new_session_id()

    assert is_csrf_token(mine, csrf_token(mine).encode())
    assert not is_csrf_token(mine, csrf_token(other).encode())
    assert not is_csrf_token(mine, b"\xf1")
    assert mine not in csrf_token(mine)


@pytest.mark.parametrize(
    ("expires_in", "unused_for", "valid"),
    [
        (SECOND, timedelta(days=14) - SECOND, True),
        (timedelta(0), timedelta(0), False),
        (SECOND, timedelta(days=14), False),
    ],
)
def test_ac_wp008_a_session_ends_at_its_date_or_after_14_days_unused(
    expires_in: timedelta,
    unused_for: timedelta,
    valid: bool,  # noqa: FBT001
) -> None:
    assert is_session_valid(NOW + expires_in, NOW - unused_for, NOW) is valid


def test_ac_wp008_a_username_is_normalized() -> None:
    assert check_new_username("jose\u0301") == "josé" == normalize_username("jose\u0301")


@pytest.mark.parametrize("name", ["", "a" * 65, " me", "me ", "a\x00b", "a\nb", "\ud800"])
def test_ac_wp008_a_bad_username_is_refused(name: str) -> None:
    with pytest.raises(UsernameError):
        check_new_username(name)
