"""Who may use the desk, decided by the server, never by Clerk's signup setting."""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, Protocol

AdmissionMode = Literal["owner_only", "invited", "open"]
MODES: tuple[AdmissionMode, ...] = ("owner_only", "invited", "open")
DEFAULT_MODE: AdmissionMode = "owner_only"


class Admittable(Protocol):
    @property
    def enabled(self) -> bool: ...

    @property
    def admitted_via(self) -> str | None: ...

    @property
    def is_legacy_owner(self) -> bool: ...


@dataclass(frozen=True)
class AdmissionPolicy:
    """Unknown configuration admits nobody, not even the owner."""

    mode: AdmissionMode | None

    @classmethod
    def from_environment(
        cls, environment: Mapping[str, str] | None = None
    ) -> "AdmissionPolicy":
        source = os.environ if environment is None else environment
        value = source.get("PORTFOLIO_ADMISSION_MODE", DEFAULT_MODE).strip()
        return cls(value if value in MODES else None)  # type: ignore[arg-type]

    @property
    def configured(self) -> bool:
        return self.mode is not None

    @property
    def creates_on_first_session(self) -> bool:
        return self.mode == "open"

    def admits(self, user: Admittable | None) -> bool:
        if self.mode is None or user is None or not user.enabled:
            return False
        if user.is_legacy_owner:
            return True
        if self.mode == "owner_only":
            return False
        # Open mode admits only accounts that exist: the first verified session
        # created them, and returning to invited mode keeps unmarked ones out.
        if user.admitted_via == "invited":
            return True
        return self.mode == "open" and user.admitted_via == "open"
