import asyncio
import importlib.util
import json
import os
import subprocess
import sys
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from portfolio_mcp.fixtures import FixturePortfolioProvider
from tests.tenant_support import create_app

SCRIPTS = Path(__file__).resolve().parents[1] / ".agents/skills/verify/scripts"


def load_helper(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


helper = load_helper("verify_dashboard")
seeder = load_helper("seed_history")
bot_token_check = load_helper("check_bot_tokens")
sys.path.insert(0, str(SCRIPTS))
memo_check = load_helper("check_memos")
backtester_check = load_helper("verify_backtester")


def state_for(tmp_path, monkeypatch):
    runs = tmp_path / "runs"
    runs.mkdir()
    evidence = tmp_path / "evidence"
    monkeypatch.setattr(helper, "RUNS", runs)
    monkeypatch.setattr(helper, "EVIDENCE", evidence)
    run = runs / "run-example"
    run.mkdir()
    proof = evidence / run.name
    proof.mkdir(parents=True)
    state = {
        "root": str(helper.ROOT),
        "run_dir": str(run),
        "evidence_dir": str(proof),
        "mode": "fixture",
        "api_port": 18001,
        "dashboard_port": 18002,
        "processes": [],
    }
    (run / "state.json").write_text(json.dumps(state))
    return run, proof, state


def test_launcher_environment_uses_allowlist_and_fixed_fixture_modes(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("PRIVATE_VALUE", "synthetic-test-value")
    monkeypatch.setenv("NODE_OPTIONS", "--require=/does-not-exist")
    monkeypatch.setenv("PORTFOLIO_PROVIDER", "unsupported-test-mode")
    env = helper.environment(tmp_path)
    assert "PRIVATE_VALUE" not in env
    assert "NODE_OPTIONS" not in env
    assert env["PORTFOLIO_PROVIDER"] == "fixture"
    assert env["MARKET_DATA_PROVIDER"] == "fixture"
    assert env["EXECUTION_PROVIDER"] == "fixture"
    assert env["PORTFOLIO_DATABASE_URL"] == f"sqlite:///{tmp_path}/portfolio.sqlite"


def test_paper_launcher_pins_broker_and_passes_only_paper_keys(monkeypatch, tmp_path):
    for name, value in {
        "ALPACA_PAPER_API_KEY": "paper-key",
        "ALPACA_PAPER_SECRET_KEY": "paper-secret",
        "ALPACA_API_KEY": "live-key",
        "ALPACA_SECRET_KEY": "live-secret",
        "ALPACA_TRADING_BASE_URL": "https://api.alpaca.markets",
        "ALPACA_ALLOW_LIVE": "true",
        "SNAPTRADE_CLIENT_ID": "other-provider",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(sys, "argv", ["verify_dashboard.py", "start", "--paper"])
    api = {}

    def start(history, paper_credentials, simulated):
        assert not history
        assert not simulated
        assert not set(helper.PAPER_KEYS) & os.environ.keys()
        api.update(helper.environment(tmp_path, paper_credentials=paper_credentials))

    monkeypatch.setattr(helper, "start", start)
    helper.main()
    assert api["PORTFOLIO_PROVIDER"] == api["MARKET_DATA_PROVIDER"] == "alpaca"
    assert api["ALPACA_TRADING_BASE_URL"] == "https://paper-api.alpaca.markets"
    assert api["ALPACA_ALLOW_LIVE"] == "false"
    assert api["ALPACA_PAPER_API_KEY"] == "paper-key"
    assert api["ALPACA_PAPER_SECRET_KEY"] == "paper-secret"
    assert (
        not {"ALPACA_API_KEY", "ALPACA_SECRET_KEY", "SNAPTRADE_CLIENT_ID"} & api.keys()
    )
    assert not any(name.startswith("ALPACA_") for name in helper.environment(tmp_path))


@pytest.mark.parametrize(
    "arguments",
    [
        ["start"],
        ["start", "--history"],
        ["doctor", "run"],
        ["cleanup", "run"],
        ["--help"],
    ],
)
def test_other_launcher_commands_delete_paper_keys_without_reading(
    arguments, monkeypatch
):
    for name in helper.PAPER_KEYS:
        monkeypatch.setenv(name, "synthetic")
    monkeypatch.setattr(sys, "argv", ["verify_dashboard.py", *arguments])
    getitem = type(os.environ).__getitem__

    def reject_paper_reads(environ, key):
        assert key not in helper.PAPER_KEYS
        return getitem(environ, key)

    def assert_scrubbed(*args):
        assert not set(helper.PAPER_KEYS) & set(os.environ)

    with monkeypatch.context() as patches:
        patches.setattr(type(os.environ), "__getitem__", reject_paper_reads)
        patches.setattr(helper, "start", assert_scrubbed)
        patches.setattr(helper, "load", assert_scrubbed)
        patches.setattr(helper, "doctor", assert_scrubbed)
        patches.setattr(helper, "cleanup", assert_scrubbed)
        if arguments == ["--help"]:
            with pytest.raises(SystemExit) as exit_info:
                helper.main()
            assert exit_info.value.code == 0
            assert_scrubbed()
        else:
            helper.main()


def test_paper_launcher_refuses_missing_paper_keys(monkeypatch, tmp_path):
    monkeypatch.delenv("ALPACA_PAPER_API_KEY", raising=False)
    monkeypatch.setenv("ALPACA_API_KEY", "live-key")
    with pytest.raises(RuntimeError, match="Paper credentials missing"):
        helper.environment(tmp_path, paper_credentials={})


def test_doctor_subprocesses_never_inherit_paper_keys(tmp_path, monkeypatch):
    _, _, state = state_for(tmp_path, monkeypatch)
    for name in helper.PAPER_KEYS:
        monkeypatch.setenv(name, "synthetic")
    state["processes"] = [
        {"name": name, "pid": pid, "stamp": "started"}
        for name, pid in (("api", 5001), ("dashboard", 5002))
    ]
    invoked = []

    def run(command, *, env, **kwargs):
        assert not set(helper.PAPER_KEYS) & env.keys()
        invoked.append(command[0])
        stdout = "started" if command[0] == "ps" else "5001"
        return subprocess.CompletedProcess(command, 0, stdout=stdout)

    monkeypatch.setattr(helper.subprocess, "run", run)
    monkeypatch.setattr(helper.os, "getpgid", lambda pid: pid)
    with pytest.raises(RuntimeError, match="dashboard port is not owned"):
        helper.doctor(state)
    assert invoked == ["ps", "lsof", "ps", "lsof"]


def test_generated_vite_config_loads_with_isolated_environment_and_proxy(tmp_path):
    config = helper.vite_config(tmp_path, 18001)
    result = subprocess.run(
        [
            "node",
            "--input-type=module",
            "-e",
            "const {default:c}=await import(process.argv[1]);"
            "console.log(JSON.stringify({root:c.root,envDir:c.envDir,"
            "proxy:c.server.proxy,plugins:c.plugins.length}));",
            config.as_uri(),
        ],
        cwd=tmp_path,
        env=helper.environment(tmp_path),
        check=True,
        capture_output=True,
        text=True,
    )
    loaded = json.loads(result.stdout)
    assert loaded["envDir"] == str(tmp_path)
    assert loaded["root"] == str(helper.ROOT / "dashboard")
    assert loaded["proxy"] == {"/api": "http://127.0.0.1:18001"}
    assert loaded["plugins"] == 1


def test_cleanup_preserves_proof_and_logs(tmp_path, monkeypatch):
    run, proof, _ = state_for(tmp_path, monkeypatch)
    (proof / "verification-summary.md").write_text("Browser check: BLOCKED\n")
    (run / "portfolio.sqlite").write_text("synthetic scratch database")
    (run / "api.log").write_text("fixture log\n")
    helper.cleanup(helper.load(run))
    assert not run.exists()
    assert (proof / "verification-summary.md").read_text() == "Browser check: BLOCKED\n"
    assert (proof / "api.log").read_text() == "fixture log\n"


def test_cleanup_rejects_arbitrary_paths_and_mismatched_evidence(tmp_path, monkeypatch):
    run, proof, state = state_for(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match="RUN_DIR"):
        helper.load(tmp_path)
    state["evidence_dir"] = str(tmp_path / "unrelated")
    (run / "state.json").write_text(json.dumps(state))
    with pytest.raises(ValueError, match="checkout"):
        helper.load(run)
    assert run.exists() and proof.exists()


def test_stop_never_signals_a_reused_process_identity(monkeypatch):
    monkeypatch.setattr(helper, "stamp", lambda pid: "new creation time")
    signals = []
    monkeypatch.setattr(helper.os, "killpg", lambda pid, signal: signals.append(pid))
    with pytest.raises(RuntimeError, match="identity changed"):
        helper.stop({"processes": [{"pid": 999999, "stamp": "old creation time"}]})
    assert not signals


def test_failed_port_binding_leaves_evidence_and_no_scratch(tmp_path, monkeypatch):
    monkeypatch.setattr(helper, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(helper, "EVIDENCE", tmp_path / "evidence")

    def blocked_port():
        raise PermissionError("Synthetic port-binding denial")

    monkeypatch.setattr(helper, "free_port", blocked_port)
    helper_path = helper.ROOT / ".venv/bin/python"
    assert helper_path.is_file()
    with pytest.raises(PermissionError):
        helper.start(history=False)
    assert list((tmp_path / "runs").iterdir()) == []
    failures = list((tmp_path / "evidence").glob("*/launch-failure.txt"))
    assert len(failures) == 1
    assert "BLOCKED" in failures[0].read_text()
    assert "Browser verification was not run" in failures[0].read_text()


@pytest.mark.parametrize(
    "instant",
    [
        datetime(2026, 11, 11, 3, 30, tzinfo=UTC),
        datetime(2026, 11, 11, 4, 30, tzinfo=UTC),
        datetime(2026, 3, 18, 4, 30, tzinfo=UTC),
    ],
)
@pytest.mark.sqlite_only
def test_seed_history_has_real_persistence_gaps_and_partial_coverage(
    tmp_path, monkeypatch, instant
):
    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return instant.astimezone(tz)

    monkeypatch.setattr(seeder, "datetime", FixedDatetime)
    path = tmp_path / "fixture.sqlite"
    asyncio.run(seeder.seed(path))
    app = create_app(
        FixturePortfolioProvider(),
        database_url=f"sqlite:///{path}",
        clock=lambda: instant,
    )
    with TestClient(app) as client:
        assert client.post("/api/connections/fixture").status_code == 200
        points = client.get("/api/overview/history").json()["history"]
        assert len(points) == 43
        dates = [date.fromisoformat(point["date"]) for point in points]
        assert max((right - left).days for left, right in zip(dates, dates[1:])) == 3
        assert any(not point["is_complete"] for point in points)
        assert all(point["accounts_total"] == 2 for point in points)
        assert len(client.get("/api/accounts").json()["accounts"]) == 2
        assert client.post("/api/refresh").json()["refresh"]["status"] == "success"
        assert len(client.get("/api/overview/history").json()["history"]) == 44
        accounts = client.get("/api/accounts").json()["accounts"]
        assert all(
            any(
                position["symbol"] == "VTI"
                for position in client.get(f"/api/accounts/{account['id']}").json()[
                    "account"
                ]["positions"]
            )
            for account in accounts
        )
    with pytest.raises(ValueError, match="new database"):
        asyncio.run(seeder.seed(path))


def test_bot_token_check_passes_against_the_real_api(tmp_path, monkeypatch):
    client = TestClient(
        create_app(
            FixturePortfolioProvider(),
            database_url=f"sqlite:///{tmp_path / 'portfolio.db'}",
        )
    )

    def call(api, method, path, token=None, payload=None):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        response = client.request(method, path, json=payload, headers=headers)
        return response.status_code, response.json()

    monkeypatch.setattr(bot_token_check, "call", call)

    assert bot_token_check.check("") == 62
    monkeypatch.setitem(bot_token_check.READS, "/api/accounts", {"macro", "research"})
    with pytest.raises(RuntimeError, match="macro GET /api/accounts"):
        bot_token_check.check("", "-again")


def test_memo_check_passes_against_the_real_api(tmp_path, monkeypatch):
    client = TestClient(
        create_app(
            FixturePortfolioProvider(),
            database_url=f"sqlite:///{tmp_path / 'portfolio.db'}",
        )
    )

    def call(api, method, path, token=None, payload=None):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        response = client.request(method, path, json=payload, headers=headers)
        return response.status_code, response.json()

    monkeypatch.setattr(memo_check.check_bot_tokens, "call", call)

    assert memo_check.check("") == 35
    assert len(client.get("/api/memos").json()["memos"]) == 4
    monkeypatch.setitem(
        memo_check.REJECTED, "macro", [memo_check.VALID["macro"], *[{}] * 5]
    )
    with pytest.raises(RuntimeError, match="macro rejected memo 0"):
        memo_check.check("", "-again")


def test_backtester_check_passes_on_the_frozen_fixture(capsys):
    assert backtester_check.main() == 0
    output = capsys.readouterr().out
    assert "PASS golden: buy-and-hold SPY returned 0.571730" in output
    assert "PASS look-ahead" in output
    assert output.strip().endswith("RESULT: PASS")
