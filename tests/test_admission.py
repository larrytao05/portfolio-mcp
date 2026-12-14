from dataclasses import dataclass

import pytest

from portfolio_mcp.admission import AdmissionPolicy


@dataclass(frozen=True)
class User:
    enabled: bool = True
    admitted_via: str | None = None
    is_legacy_owner: bool = False


OWNER = User(is_legacy_owner=True)
INVITEE = User(admitted_via="invited")
SIGNUP = User(admitted_via="open")


@pytest.mark.parametrize(
    ("mode", "owner", "invitee", "signup"),
    [
        ("owner_only", True, False, False),
        ("invited", True, True, False),
        ("open", True, True, True),
    ],
)
def test_each_mode_admits_only_its_users(mode, owner, invitee, signup) -> None:
    policy = AdmissionPolicy.from_environment({"PORTFOLIO_ADMISSION_MODE": mode})

    assert policy.admits(OWNER) is owner
    assert policy.admits(INVITEE) is invitee
    assert policy.admits(SIGNUP) is signup


def test_default_is_owner_only() -> None:
    assert AdmissionPolicy.from_environment({}).mode == "owner_only"


@pytest.mark.parametrize("value", ["", "OPEN", "everyone", "invited "])
def test_unknown_configuration_admits_nobody(value) -> None:
    policy = AdmissionPolicy.from_environment({"PORTFOLIO_ADMISSION_MODE": value})

    if value.strip() == "invited":
        assert policy.mode == "invited"
        return
    assert not policy.configured
    assert not policy.admits(OWNER)


@pytest.mark.parametrize("mode", ["owner_only", "invited", "open"])
def test_disabled_accounts_are_never_admitted(mode) -> None:
    policy = AdmissionPolicy(mode)

    assert not policy.admits(
        User(enabled=False, admitted_via="invited", is_legacy_owner=True)
    )
    assert not policy.admits(None)


def test_returning_from_open_keeps_open_signups_out() -> None:
    assert AdmissionPolicy("open").admits(SIGNUP)
    assert not AdmissionPolicy("invited").admits(SIGNUP)
    assert AdmissionPolicy("invited").admits(INVITEE)
