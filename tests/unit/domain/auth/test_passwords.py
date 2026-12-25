import unicodedata

import pytest
from app.domain.auth.passwords import (
    CURRENT_COST,
    PasswordHash,
    PasswordPolicyError,
    ScryptCost,
    check_new_password,
)

CHEAP = ScryptCost(log2_n=14)
PASSWORD = "contraseña de prueba"


def test_ac_wp008_a_hash_keeps_the_algorithm_its_cost_and_a_random_salt() -> None:
    first, second = (PasswordHash.create(PASSWORD) for _ in range(2))

    assert str(first).startswith("scrypt$17$8$1$")
    assert len(first.salt) == 16
    assert first.salt != second.salt
    assert PasswordHash.parse(str(first)) == first
    assert first.matches(PASSWORD)
    assert not first.matches(f"{PASSWORD}.")
    assert first.cost == CURRENT_COST


def test_ac_wp008_a_hash_with_an_older_cost_is_still_checked() -> None:
    stored = PasswordHash.parse(str(PasswordHash.create(PASSWORD, CHEAP)))

    assert stored.matches(PASSWORD)
    assert stored.cost != CURRENT_COST


def test_ac_wp008_a_password_is_the_same_in_every_unicode_form() -> None:
    stored = PasswordHash.create(unicodedata.normalize("NFD", PASSWORD), CHEAP)

    assert stored.matches(unicodedata.normalize("NFC", PASSWORD))


@pytest.mark.parametrize("length", [15, 128])
def test_ac_wp008_a_new_password_of_an_allowed_length_has_no_other_rule(length: int) -> None:
    assert check_new_password(" " * length) == " " * length
    assert check_new_password("n\u0303" * length) == "ñ" * length


@pytest.mark.parametrize("password", ["", "a" * 14, "n\u0303" * 14, "a" * 129, "\ud800" * 20])
def test_ac_wp008_a_new_password_outside_the_policy_is_refused(password: str) -> None:
    with pytest.raises(PasswordPolicyError) as raised:
        check_new_password(password)

    assert raised.value.__cause__ is None
    assert "aaaa" not in str(raised.value)


SALT = f"{'A' * 22}=="
KEY = f"{'A' * 43}="
DAMAGED = [
    "",
    "plain",
    "scrypt$17$8$1$$",
    f"argon2$17$8$1${SALT}${KEY}",
    f"scrypt$17$8$1${SALT}$QQ==",
    f"scrypt$17$8$1$QQ==${KEY}",
    f"scrypt$17$8$1${SALT}${'A' * 44}",
    f"scrypt$17$8$1${SALT}${KEY}\n",
    f"scrypt$13$8$1${SALT}${KEY}",
    f"scrypt$18$8$1${SALT}${KEY}",
    f"scrypt$17$9$1${SALT}${KEY}",
    f"scrypt$17$8$0${SALT}${KEY}",
    f"scrypt$17$8$4${SALT}${KEY}",
]


def test_ac_wp008_a_whole_hash_is_accepted() -> None:
    assert PasswordHash.parse(f"scrypt$17$8$1${SALT}${KEY}").key == bytes(32)


@pytest.mark.parametrize("encoded", DAMAGED)
def test_ac_wp008_a_damaged_or_unknown_hash_is_refused(encoded: str) -> None:
    with pytest.raises(ValueError, match="damaged or not supported"):
        PasswordHash.parse(encoded)


def test_ac_wp008_the_representation_of_a_hash_shows_no_key() -> None:
    stored = PasswordHash.create(PASSWORD, CHEAP)

    assert repr(stored) == "PasswordHash(ScryptCost(log2_n=14, r=8, p=1))"
