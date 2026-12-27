import json
import threading
from collections.abc import Callable, MutableMapping
from dataclasses import dataclass

from portfolio_mcp.config import SnapTradeSettings
from portfolio_mcp.credential_crypto import (
    CredentialBinding,
    CredentialCipher,
    CredentialUnavailableError,
    EncryptedCredential,
)
from portfolio_mcp.provider import PortfolioProvider
from portfolio_mcp.provider_registry import ProviderRegistry
from portfolio_mcp.schema import ProviderAppCredentialRecord
from portfolio_mcp.snaptrade import SnapTradeProvider
from portfolio_mcp.tenancy import ScopedDatabase

PROVIDER = "snaptrade"
SnapTradeFactory = Callable[[SnapTradeSettings], SnapTradeProvider]


@dataclass(frozen=True)
class StoredAppCredential:
    revision: int
    encrypted: EncryptedCredential


def _binding(user_id: str) -> CredentialBinding:
    return CredentialBinding(user_id, "app:snaptrade", PROVIDER, "read_only", "")


def stored_revision(db: ScopedDatabase) -> int | None:
    with db.sessions() as session:
        record = session.get(ProviderAppCredentialRecord, PROVIDER)
        return None if record is None else record.revision


def _stored(db: ScopedDatabase) -> StoredAppCredential | None:
    with db.sessions() as session:
        record = session.get(ProviderAppCredentialRecord, PROVIDER)
        if record is None:
            return None
        return StoredAppCredential(
            record.revision,
            EncryptedCredential(record.key_version, record.nonce, record.ciphertext),
        )


def save_settings(
    db: ScopedDatabase,
    cipher: CredentialCipher,
    settings: SnapTradeSettings,
    *,
    replacing: int | None = None,
) -> int | None:
    """Saves the keys; with `replacing`, only if that revision is still stored."""
    plaintext = json.dumps(
        {"client_id": settings.client_id, "consumer_key": settings.consumer_key},
        separators=(",", ":"),
    ).encode()
    encrypted = cipher.encrypt_bytes(_binding(db.user_id), plaintext)
    with db.sessions.begin() as session:
        record = session.get(
            ProviderAppCredentialRecord, PROVIDER, with_for_update=True
        )
        if replacing is not None and (record is None or record.revision != replacing):
            return None
        if record is None:
            record = ProviderAppCredentialRecord(provider=PROVIDER, revision=0)
            session.add(record)
        record.key_version = encrypted.key_version
        record.nonce = encrypted.nonce
        record.ciphertext = encrypted.ciphertext
        record.revision += 1
        record.updated_at = db.now()
        return record.revision


def _decrypt(
    user_id: str, cipher: CredentialCipher, stored: StoredAppCredential
) -> SnapTradeSettings:
    plaintext = cipher.decrypt_bytes(_binding(user_id), stored.encrypted)
    try:
        value = json.loads(plaintext)
        client_id, consumer_key = value["client_id"], value["consumer_key"]
    except (ValueError, KeyError, TypeError):
        raise CredentialUnavailableError("Stored credential is unavailable") from None
    if not (isinstance(client_id, str) and isinstance(consumer_key, str)):
        raise CredentialUnavailableError("Stored credential is unavailable")
    return SnapTradeSettings(client_id=client_id, consumer_key=consumer_key)


class StoredSnapTrade:
    """Keeps the owner's SnapTrade provider in step with their saved keys."""

    def __init__(
        self,
        cipher: CredentialCipher | None,
        factory: SnapTradeFactory,
        fallback: PortfolioProvider | None,
    ) -> None:
        self._cipher = cipher
        self._factory = factory
        self._fallback = fallback
        self._lock = threading.Lock()
        self._revision: int | None = None

    def sync(
        self,
        db: ScopedDatabase,
        sources: MutableMapping[str, PortfolioProvider],
        registry: ProviderRegistry | None,
    ) -> None:
        if self._cipher is None or registry is None or not db.is_legacy_owner:
            return
        with self._lock:
            if stored_revision(db) == self._revision:
                return
            stored = _stored(db)
            provider = self._fallback
            revision = None if stored is None else stored.revision
            if stored is not None:
                try:
                    settings = _decrypt(db.user_id, self._cipher, stored)
                    provider = self._factory(settings)
                    if stored.encrypted.key_version != self._cipher.current_version:
                        # A newer save wins; the next request loads it.
                        revision = (
                            save_settings(
                                db, self._cipher, settings, replacing=stored.revision
                            )
                            or stored.revision
                        )
                except CredentialUnavailableError:
                    # Fail closed: unreadable saved keys never fall back silently.
                    provider = None
            if provider is None:
                sources.pop(PROVIDER, None)
            else:
                sources[PROVIDER] = provider
            registry.set_provider(PROVIDER, provider)
            self._revision = revision
