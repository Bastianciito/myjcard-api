import hashlib
import hmac
import re
import secrets
import unicodedata
from base64 import b64decode, b64encode
from dataclasses import dataclass
from typing import Self

MIN_PASSWORD_CHARS = 15
MAX_PASSWORD_CHARS = 128
SALT_BYTES = 16
KEY_BYTES = 32
ENCODED = re.compile(r"scrypt\$(1[4-7])\$(8)\$([1-3])\$([A-Za-z0-9+/]{22}==)\$([A-Za-z0-9+/]{43}=)")


class PasswordPolicyError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class ScryptCost:
    log2_n: int = 17
    r: int = 8
    p: int = 1

    @property
    def max_memory(self) -> int:
        return 128 * self.r * ((1 << self.log2_n) + self.p + 2)


CURRENT_COST = ScryptCost()


def normalize_password(password: str) -> str:
    return unicodedata.normalize("NFC", password)


def check_new_password(password: str) -> str:
    normalized = normalize_password(password)
    if not MIN_PASSWORD_CHARS <= len(normalized) <= MAX_PASSWORD_CHARS:
        raise PasswordPolicyError(
            f"the password needs {MIN_PASSWORD_CHARS} to {MAX_PASSWORD_CHARS} characters"
        )
    try:
        normalized.encode()
    except UnicodeEncodeError:
        raise PasswordPolicyError("the password is not valid text") from None
    return normalized


@dataclass(frozen=True, slots=True)
class PasswordHash:
    cost: ScryptCost
    salt: bytes
    key: bytes

    @classmethod
    def create(cls, password: str, cost: ScryptCost = CURRENT_COST) -> Self:
        salt = secrets.token_bytes(SALT_BYTES)
        return cls(cost, salt, _derive(password, salt, cost, KEY_BYTES))

    @classmethod
    def parse(cls, encoded: str) -> Self:
        match = ENCODED.fullmatch(encoded)
        if match is None:
            raise ValueError("the password hash is damaged or not supported")
        log2_n, r, p, salt, key = match.groups()
        return cls(ScryptCost(int(log2_n), int(r), int(p)), b64decode(salt), b64decode(key))

    def matches(self, password: str) -> bool:
        return hmac.compare_digest(_derive(password, self.salt, self.cost, len(self.key)), self.key)

    def __str__(self) -> str:
        cost = f"{self.cost.log2_n}${self.cost.r}${self.cost.p}"
        return f"scrypt${cost}${b64encode(self.salt).decode()}${b64encode(self.key).decode()}"

    def __repr__(self) -> str:
        return f"PasswordHash({self.cost})"


def _derive(password: str, salt: bytes, cost: ScryptCost, length: int) -> bytes:
    return hashlib.scrypt(
        normalize_password(password).encode(),
        salt=salt,
        n=1 << cost.log2_n,
        r=cost.r,
        p=cost.p,
        maxmem=cost.max_memory,
        dklen=length,
    )


UNKNOWN_USER = PasswordHash(CURRENT_COST, bytes(SALT_BYTES), bytes(KEY_BYTES))
