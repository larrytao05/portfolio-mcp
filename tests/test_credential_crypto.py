import base64
import logging
from dataclasses import replace

import pytest

from portfolio_mcp.config import AlpacaMarketDataSettings
from portfolio_mcp.credential_crypto import (
    CredentialBinding,
    CredentialCipher,
    CredentialUnavailableError,
    EncryptedCredential,
    PaperCredentials,
)

API_SENTINEL = "PKSENTINELAPIKEY0001"
SECRET_SENTINEL = "SECRETSENTINELVALUE000000000000000000001"
KEY_A = bytes(range(32))
KEY_B = bytes(range(32, 64))
BINDING = CredentialBinding("user-a", "conn-1", "alpaca", "paper", "upstream-1")


def _env(key: bytes, version: str = "1", **extra: str) -> dict[str, str]:
    return {
        "CREDENTIAL_ENCRYPTION_KEY": base64.b64encode(key).decode(),
        "CREDENTIAL_ENCRYPTION_KEY_VERSION": version,
        **extra,
    }


def _credentials() -> PaperCredentials:
    return PaperCredentials(API_SENTINEL, SECRET_SENTINEL)


def test_round_trip_uses_fresh_nonce_and_hides_plaintext() -> None:
    cipher = CredentialCipher.from_environment(_env(KEY_A))
    first = cipher.encrypt(BINDING, _credentials())
    second = cipher.encrypt(BINDING, _credentials())
    assert len(first.nonce) == 12
    assert first.nonce != second.nonce
    for value in (first.ciphertext, second.ciphertext):
        assert API_SENTINEL.encode() not in value
        assert SECRET_SENTINEL.encode() not in value
    assert cipher.decrypt(BINDING, first) == _credentials()


@pytest.mark.parametrize(
    "field",
    ["user_id", "connection_id", "provider", "environment", "upstream_account_id"],
)
def test_ciphertext_is_bound_to_owner_and_connection(field: str) -> None:
    cipher = CredentialCipher.from_environment(_env(KEY_A))
    encrypted = cipher.encrypt(BINDING, _credentials())
    with pytest.raises(CredentialUnavailableError) as error:
        cipher.decrypt(replace(BINDING, **{field: "other"}), encrypted)
    assert SECRET_SENTINEL not in str(error.value)


def test_corrupt_or_swapped_ciphertext_is_unavailable() -> None:
    cipher = CredentialCipher.from_environment(_env(KEY_A))
    encrypted = cipher.encrypt(BINDING, _credentials())
    other = cipher.encrypt(
        replace(BINDING, connection_id="conn-2"), PaperCredentials("A" * 20, "B" * 40)
    )
    corrupt = bytes([encrypted.ciphertext[0] ^ 1]) + encrypted.ciphertext[1:]
    for candidate in (
        replace(encrypted, ciphertext=corrupt),
        replace(encrypted, nonce=other.nonce),
        replace(encrypted, ciphertext=other.ciphertext),
        replace(encrypted, nonce=b"short"),
        replace(encrypted, key_version=9),
    ):
        with pytest.raises(CredentialUnavailableError):
            cipher.decrypt(BINDING, candidate)


def test_key_version_is_authenticated() -> None:
    old = CredentialCipher({1: KEY_A}, 1)
    encrypted = old.encrypt(BINDING, _credentials())
    rotated = CredentialCipher({1: KEY_A, 2: KEY_A}, 2)
    with pytest.raises(CredentialUnavailableError):
        rotated.decrypt(BINDING, replace(encrypted, key_version=2))


def test_previous_key_supports_bounded_rotation() -> None:
    old = CredentialCipher.from_environment(_env(KEY_A))
    stored = old.encrypt(BINDING, _credentials())
    rotating = CredentialCipher.from_environment(
        _env(
            KEY_B,
            "2",
            CREDENTIAL_ENCRYPTION_PREVIOUS_KEY=base64.b64encode(KEY_A).decode(),
            CREDENTIAL_ENCRYPTION_PREVIOUS_KEY_VERSION="1",
        )
    )
    assert rotating.needs_rotation(stored)
    renewed = rotating.reencrypt(BINDING, stored)
    assert renewed.key_version == 2 and not rotating.needs_rotation(renewed)
    retired = CredentialCipher.from_environment(_env(KEY_B, "2"))
    assert retired.decrypt(BINDING, renewed) == _credentials()
    with pytest.raises(CredentialUnavailableError):
        retired.decrypt(BINDING, stored)


@pytest.mark.parametrize(
    "environment",
    [
        {},
        {"CREDENTIAL_ENCRYPTION_KEY": "not base64!"},
        {"CREDENTIAL_ENCRYPTION_KEY": base64.b64encode(b"short").decode()},
        _env(KEY_A, "0"),
        _env(KEY_A, "x"),
        _env(
            KEY_A,
            "1",
            CREDENTIAL_ENCRYPTION_PREVIOUS_KEY=base64.b64encode(KEY_B).decode(),
        ),
        _env(
            KEY_A,
            "1",
            CREDENTIAL_ENCRYPTION_PREVIOUS_KEY=base64.b64encode(KEY_B).decode(),
            CREDENTIAL_ENCRYPTION_PREVIOUS_KEY_VERSION="1",
        ),
    ],
)
def test_missing_or_invalid_key_configuration_fails_closed(
    environment: dict[str, str],
) -> None:
    with pytest.raises(CredentialUnavailableError):
        CredentialCipher.from_environment(environment)


def test_secrets_are_absent_from_reprs_and_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    cipher = CredentialCipher.from_environment(_env(KEY_A))
    encrypted = cipher.encrypt(BINDING, _credentials())
    settings = AlpacaMarketDataSettings(API_SENTINEL, SECRET_SENTINEL)
    with caplog.at_level(logging.DEBUG):
        logging.getLogger("test").info(
            "%r %r %r %r", _credentials(), encrypted, cipher, settings
        )
    text = caplog.text + repr(EncryptedCredential(1, b"n" * 12, b"c"))
    assert API_SENTINEL not in text
    assert SECRET_SENTINEL not in text
    assert base64.b64encode(KEY_A).decode() not in text
