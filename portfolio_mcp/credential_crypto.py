import base64
import binascii
import json
import os
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

KEY_BYTES = 32
NONCE_BYTES = 12


class CredentialUnavailableError(ValueError):
    pass


@dataclass(frozen=True)
class CredentialBinding:
    user_id: str
    connection_id: str
    provider: str
    environment: str
    upstream_account_id: str

    def associated_data(self, key_version: int) -> bytes:
        return json.dumps(
            {
                "connection_id": self.connection_id,
                "environment": self.environment,
                "key_version": key_version,
                "provider": self.provider,
                "upstream_account_id": self.upstream_account_id,
                "user_id": self.user_id,
            },
            separators=(",", ":"),
            sort_keys=True,
        ).encode()


@dataclass(frozen=True)
class PaperCredentials:
    api_key: str = field(repr=False)
    secret_key: str = field(repr=False)

    def __repr__(self) -> str:
        return "PaperCredentials(<redacted>)"

    def to_bytes(self) -> bytes:
        return json.dumps(
            {"api_key": self.api_key, "secret_key": self.secret_key},
            separators=(",", ":"),
        ).encode()

    @classmethod
    def from_bytes(cls, value: bytes) -> "PaperCredentials":
        try:
            data = json.loads(value)
        except ValueError:
            raise CredentialUnavailableError(
                "Stored credential is unavailable"
            ) from None
        if (
            not isinstance(data, dict)
            or not isinstance(data.get("api_key"), str)
            or not isinstance(data.get("secret_key"), str)
        ):
            raise CredentialUnavailableError("Stored credential is unavailable")
        return cls(data["api_key"], data["secret_key"])


@dataclass(frozen=True)
class EncryptedCredential:
    key_version: int
    nonce: bytes = field(repr=False)
    ciphertext: bytes = field(repr=False)


def _decode_key(value: str) -> bytes:
    try:
        key = base64.b64decode(value.strip(), validate=True)
    except (binascii.Error, ValueError):
        raise CredentialUnavailableError(
            "Credential encryption is unavailable"
        ) from None
    if len(key) != KEY_BYTES:
        raise CredentialUnavailableError("Credential encryption is unavailable")
    return key


def _decode_version(value: str | None, default: int) -> int:
    if value is None or value == "":
        return default
    if not value.isdigit() or int(value) < 1:
        raise CredentialUnavailableError("Credential encryption is unavailable")
    return int(value)


class CredentialCipher:
    def __init__(self, keys: Mapping[int, bytes], current_version: int) -> None:
        if current_version not in keys or len(keys) > 2:
            raise CredentialUnavailableError("Credential encryption is unavailable")
        if any(len(key) != KEY_BYTES or version < 1 for version, key in keys.items()):
            raise CredentialUnavailableError("Credential encryption is unavailable")
        self._keys = {version: AESGCM(key) for version, key in keys.items()}
        self.current_version = current_version

    def __repr__(self) -> str:
        return f"CredentialCipher(current_version={self.current_version})"

    @classmethod
    def from_environment(
        cls, environment: Mapping[str, str] | None = None
    ) -> "CredentialCipher":
        source = os.environ if environment is None else environment
        current = source.get("CREDENTIAL_ENCRYPTION_KEY", "")
        if not current:
            raise CredentialUnavailableError("Credential encryption is unavailable")
        version = _decode_version(source.get("CREDENTIAL_ENCRYPTION_KEY_VERSION"), 1)
        keys = {version: _decode_key(current)}
        previous = source.get("CREDENTIAL_ENCRYPTION_PREVIOUS_KEY", "")
        if previous:
            previous_version = _decode_version(
                source.get("CREDENTIAL_ENCRYPTION_PREVIOUS_KEY_VERSION"), 0
            )
            if previous_version in (0, version):
                raise CredentialUnavailableError("Credential encryption is unavailable")
            keys[previous_version] = _decode_key(previous)
        return cls(keys, version)

    def encrypt(
        self, binding: CredentialBinding, credentials: PaperCredentials
    ) -> EncryptedCredential:
        return self.encrypt_bytes(binding, credentials.to_bytes())

    def encrypt_bytes(
        self, binding: CredentialBinding, plaintext: bytes
    ) -> EncryptedCredential:
        nonce = secrets.token_bytes(NONCE_BYTES)
        version = self.current_version
        ciphertext = self._keys[version].encrypt(
            nonce, plaintext, binding.associated_data(version)
        )
        return EncryptedCredential(version, nonce, ciphertext)

    def decrypt(
        self, binding: CredentialBinding, encrypted: EncryptedCredential
    ) -> PaperCredentials:
        return PaperCredentials.from_bytes(self.decrypt_bytes(binding, encrypted))

    def decrypt_bytes(
        self, binding: CredentialBinding, encrypted: EncryptedCredential
    ) -> bytes:
        key = self._keys.get(encrypted.key_version)
        if key is None or len(encrypted.nonce) != NONCE_BYTES:
            raise CredentialUnavailableError("Stored credential is unavailable")
        try:
            plaintext: bytes = key.decrypt(
                encrypted.nonce,
                encrypted.ciphertext,
                binding.associated_data(encrypted.key_version),
            )
        except InvalidTag:
            raise CredentialUnavailableError(
                "Stored credential is unavailable"
            ) from None
        return plaintext

    def needs_rotation(self, encrypted: EncryptedCredential) -> bool:
        return encrypted.key_version != self.current_version

    def reencrypt(
        self, binding: CredentialBinding, encrypted: EncryptedCredential
    ) -> EncryptedCredential:
        return self.encrypt(binding, self.decrypt(binding, encrypted))
