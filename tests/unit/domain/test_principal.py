from uuid import UUID

import pytest
from app.domain.principal import Principal

USER_ID = UUID("0193f6c2-0000-7000-8000-000000000001")


def test_ac_wp008_principal_is_written_as_in_the_spec() -> None:
    assert str(Principal(USER_ID)) == f"user:{USER_ID}"
    assert str(Principal(USER_ID, "7Hq2")) == f"user:{USER_ID}|pat:7Hq2"


@pytest.mark.parametrize("token", ["", "7Hq2\n", "a b", "mjc_pat_7Hq2", "x" * 23, "é"])
def test_ac_wp008_principal_refuses_what_is_not_a_public_id_without_quoting_it(token: str) -> None:
    with pytest.raises(ValueError, match="1 to 22 letters or digits") as raised:
        Principal(USER_ID, token)

    assert not token or token not in str(raised.value)
