#!/usr/bin/env python3
import argparse
import base64
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from contextlib import suppress
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[4]
RUNS = Path(tempfile.gettempdir()) / "portfolio-fixture-verification"
EVIDENCE = ROOT / ".audit" / "verification-evidence"
PAPER_KEYS = ("ALPACA_PAPER_API_KEY", "ALPACA_PAPER_SECRET_KEY")
PAPER_LIMITS = {"max_order_shares": "1", "max_order_notional_usd": "500"}
GOOGLE = "google-sign-in"
SNAPTRADE = "snaptrade-setup"
GOOGLE_OWNER_SUBJECT = "100000000000000000001"
GOOGLE_CLIENT_ID = "verify.apps.googleusercontent.com"


def tool_environment():
    safe = ("PATH", "HOME", "TMPDIR", "SYSTEMROOT", "LANG", "LC_ALL")
    return {key: os.environ[key] for key in safe if key in os.environ}


def environment(run_dir, *, paper_credentials=None):
    env = tool_environment()
    env.update(
        PORTFOLIO_PROVIDER="fixture",
        MARKET_DATA_PROVIDER="fixture",
        EXECUTION_PROVIDER="fixture",
        SCHWAB_EXECUTION_ENABLED="false",
        PORTFOLIO_DATABASE_URL=f"sqlite:///{run_dir / 'portfolio.sqlite'}",
        PORTFOLIO_FIXTURE_IDENTITY="1",
        PYTHONPATH=str(ROOT),
        PYTHONUNBUFFERED="1",
    )
    if paper_credentials is not None:
        if any(not paper_credentials.get(name) for name in PAPER_KEYS):
            raise RuntimeError(
                "Paper credentials missing; bind " + " and ".join(PAPER_KEYS)
            )
        env.update({name: paper_credentials[name] for name in PAPER_KEYS})
        env.update(
            PORTFOLIO_PROVIDER="alpaca",
            MARKET_DATA_PROVIDER="alpaca",
            ALPACA_TRADING_BASE_URL="https://paper-api.alpaca.markets",
            ALPACA_ALLOW_LIVE="false",
            CREDENTIAL_ENCRYPTION_KEY=base64.b64encode(
                secrets.token_bytes(32)
            ).decode(),
        )
    return env


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def stamp(pid):
    result = subprocess.run(
        ["ps", "-p", str(pid), "-o", "lstart="],
        env=tool_environment(),
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout.strip()


def load(run_dir):
    run_dir = run_dir.resolve()
    if run_dir.parent != RUNS.resolve():
        raise ValueError("Use only the RUN_DIR printed by this helper.")
    state = json.loads((run_dir / "state.json").read_text())
    if (
        state["root"] != str(ROOT)
        or state["run_dir"] != str(run_dir)
        or state["evidence_dir"] != str(EVIDENCE / run_dir.name)
        or state["mode"] not in {"fixture", "paper", GOOGLE, SNAPTRADE}
    ):
        raise ValueError("Run state does not match this checkout.")
    for key in ports(state).values():
        if type(state[key]) is not int or not 1024 <= state[key] <= 65535:
            raise ValueError("Invalid verification port.")
    return state


def ports(state):
    names = {"api": "api_port", "dashboard": "dashboard_port"}
    if state["mode"] == GOOGLE:
        names.update(google_stub="stub_port")
    if state["mode"] == SNAPTRADE:
        names.update(snaptrade_stub="stub_port")
    return names


def stop(state):
    for item in reversed(state["processes"]):
        pid = item["pid"]
        current = stamp(pid)
        if not current:
            continue
        if pid <= 1 or pid == os.getpgrp() or current != item["stamp"]:
            raise RuntimeError("Process identity changed; refusing to signal it.")
        try:
            os.killpg(pid, signal.SIGTERM)
        except ProcessLookupError:
            continue
        deadline = time.monotonic() + 4
        while stamp(pid) == current and time.monotonic() < deadline:
            time.sleep(0.1)
        if stamp(pid) == current:
            try:
                os.killpg(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def get(url):
    with urllib.request.urlopen(url, timeout=2) as response:
        return response.read()


def google_environment(run_dir, state, client_secret):
    env = environment(run_dir)
    del env["PORTFOLIO_FIXTURE_IDENTITY"]
    env.update(
        GOOGLE_CLIENT_ID=GOOGLE_CLIENT_ID,
        GOOGLE_CLIENT_SECRET=client_secret,
        PORTFOLIO_PUBLIC_ORIGIN=f"http://127.0.0.1:{state['dashboard_port']}",
        PORTFOLIO_OWNER_GOOGLE_SUBJECT=GOOGLE_OWNER_SUBJECT,
        PORTFOLIO_GOOGLE_OIDC_STUB=f"http://127.0.0.1:{state['stub_port']}",
    )
    return env


def closed_without_session(web, stub):
    session = json.loads(get(f"{web}/api/auth/session"))
    if session.get("login_required") is not True or session.get("authenticated"):
        raise RuntimeError("The API does not require sign-in.")
    try:
        get(f"{web}/api/accounts")
        raise RuntimeError("The API served a caller without a session.")
    except urllib.error.HTTPError as error:
        if error.code != 401:
            raise
    if not json.loads(get(f"{stub}/jwks"))["keys"]:
        raise RuntimeError("The stub provider has no signing key.")


def api_request(api, path, method, payload=None):
    request = urllib.request.Request(
        api + path,
        data=json.dumps(payload).encode() if payload is not None else None,
        headers={"Content-Type": "application/json"},
        method=method,
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)


def paper_account(api):
    connections = json.loads(get(f"{api}/api/connections"))
    if connections["configured"] != {
        "alpaca_paper": True,
        "snaptrade": False,
        "fixture": False,
    }:
        raise RuntimeError(
            "Paper requires Alpaca as the only configured portfolio provider."
        )
    accounts = connections["accounts"]
    if len(accounts) != 1 or not (
        accounts[0]["provider_route"] == "alpaca"
        and accounts[0]["environment"] == "paper"
        and accounts[0]["active"]
        and accounts[0]["included"]
    ):
        raise RuntimeError(
            "Expected exactly one included, connected Alpaca paper account."
        )
    return accounts[0]


def prepare_paper(api, paper_credentials):
    api_request(
        api,
        "/api/connections/alpaca/paper",
        "POST",
        {
            "api_key": paper_credentials["ALPACA_PAPER_API_KEY"],
            "secret_key": paper_credentials["ALPACA_PAPER_SECRET_KEY"],
        },
    )
    account = paper_account(api)
    refresh = api_request(api, "/api/refresh", "POST")["refresh"]
    if refresh["status"] != "success":
        raise RuntimeError("Alpaca paper portfolio refresh was not successful.")
    account_path = f"/api/accounts/{quote(account['account_id'], safe='')}"
    capability = json.loads(get(f"{api}{account_path}/capabilities"))["capability"]
    if not capability["is_trade_capable"]:
        raise RuntimeError("Alpaca paper account is not currently eligible to trade.")
    api_request(
        api,
        f"{account_path}/connection-settings",
        "PUT",
        {"trade_enabled": True, "version": account["version"]},
    )
    api_request(
        api,
        "/api/trading/settings",
        "PUT",
        {
            "live_trading_enabled": True,
            "kill_switch_active": False,
            "version": 0,
            "pilot_only": False,
            **PAPER_LIMITS,
        },
    )


def doctor(state, *, before_setup=False):
    names = ports(state)
    if sorted(item["name"] for item in state["processes"]) != sorted(names):
        raise RuntimeError("Unexpected verification service processes recorded.")
    for name, key in names.items():
        port = state[key]
        process = next(item for item in state["processes"] if item["name"] == name)
        if not process["stamp"] or stamp(process["pid"]) != process["stamp"]:
            raise RuntimeError(f"The {name} process is not running.")
        listeners = subprocess.run(
            ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"],
            env=tool_environment(),
            capture_output=True,
            text=True,
            check=False,
        )
        pids = [int(value) for value in listeners.stdout.split() if value.isdigit()]
        if not pids or any(os.getpgid(pid) != process["pid"] for pid in pids):
            raise RuntimeError(f"The {name} port is not owned by this run.")
    api = f"http://127.0.0.1:{state['api_port']}"
    web = f"http://127.0.0.1:{state['dashboard_port']}"
    if b"Portfolio Dashboard" not in get(web):
        raise RuntimeError("Unexpected dashboard page.")
    if state["mode"] == GOOGLE:
        # Everything else, health included, needs the owner's browser session.
        closed_without_session(web, f"http://127.0.0.1:{state['stub_port']}")
        return api
    if json.loads(get(f"{api}/api/health")) != {"status": "ok"}:
        raise RuntimeError("API health failed.")
    if json.loads(get(f"{api}/api/accounts")) != json.loads(get(f"{web}/api/accounts")):
        raise RuntimeError("Dashboard proxy targets a different API.")
    json.loads(get(f"{web}/api/overview"))["overview"]["status"]
    settings = json.loads(get(f"{api}/api/trading/settings"))["settings"]
    if state["mode"] == "paper" and not before_setup:
        if (
            not paper_account(api)["trade_enabled"]
            or not settings["live_trading_enabled"]
            or settings["kill_switch_active"]
            or any(settings[name] != limit for name, limit in PAPER_LIMITS.items())
        ):
            raise RuntimeError(
                "Paper account permission or safeguards differ from setup."
            )
    elif settings["live_trading_enabled"] or not settings["kill_switch_active"]:
        raise RuntimeError("Safeguards differ from the blocked launch baseline.")
    return api


def vite_config(run_dir, api_port):
    config = {
        "root": str(ROOT / "dashboard"),
        "envDir": str(run_dir),
        "envPrefix": "VERIFY_PUBLIC_",
        "cacheDir": str(run_dir / "vite-cache"),
        "server": {"proxy": {"/api": f"http://127.0.0.1:{api_port}"}},
    }
    package = json.dumps(str(ROOT / "dashboard/package.json"))
    path = run_dir / "vite.config.mjs"
    path.write_text(
        'import {createRequire} from "node:module";\n'
        f"const require = createRequire({package});\n"
        "const plugin = require.resolve('@vitejs/plugin-react');\n"
        "const react = (await import(plugin)).default;\n"
        f"export default {{...{json.dumps(config)}, plugins: [react()]}};\n"
    )
    return path


def cleanup(state):
    stop(state)
    run_dir = Path(state["run_dir"])
    for log in run_dir.glob("*.log"):
        shutil.copyfile(log, Path(state["evidence_dir"]) / log.name)
    shutil.rmtree(run_dir)
    print(f"Scratch removed; evidence remains at {state['evidence_dir']}")


def start(history, paper_credentials=None, google=False, snaptrade=False):
    paper = paper_credentials is not None
    python = ROOT / ".venv/bin/python"
    vite = ROOT / "dashboard/node_modules/vite/bin/vite.js"
    if not python.is_file() or not vite.is_file() or not shutil.which("lsof"):
        raise RuntimeError(
            "Install locked Python/dashboard dependencies and lsof first."
        )
    RUNS.mkdir(parents=True, exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix="run-", dir=RUNS)).resolve()
    evidence_dir = EVIDENCE / run_dir.name
    evidence_dir.mkdir(parents=True)
    state = {
        "root": str(ROOT),
        "run_dir": str(run_dir),
        "evidence_dir": str(evidence_dir),
        "mode": "paper"
        if paper
        else GOOGLE
        if google
        else SNAPTRADE
        if snaptrade
        else "fixture",
        "history_seeded": history,
        "processes": [],
    }
    print(f"RUN_DIR={run_dir}", flush=True)
    print(f"EVIDENCE_DIR={evidence_dir}", flush=True)
    try:
        api_environment = environment(run_dir, paper_credentials=paper_credentials)
        state["api_port"] = free_port()
        state["dashboard_port"] = free_port()
        while state["dashboard_port"] == state["api_port"]:
            state["dashboard_port"] = free_port()
        if google or snaptrade:
            state["stub_port"] = free_port()
            while state["stub_port"] in {state["api_port"], state["dashboard_port"]}:
                state["stub_port"] = free_port()
        if snaptrade:
            api_environment.update(
                CREDENTIAL_ENCRYPTION_KEY=base64.b64encode(
                    secrets.token_bytes(32)
                ).decode(),
                PORTFOLIO_SNAPTRADE_API_STUB=f"http://127.0.0.1:{state['stub_port']}",
            )
        if google:
            client_secret = secrets.token_urlsafe(24)
            api_environment = google_environment(run_dir, state, client_secret)
            subprocess.run(
                [str(python), "-m", "portfolio_mcp.users", "bind-owner"],
                env=api_environment,
                cwd=ROOT,
                check=True,
                stdout=subprocess.DEVNULL,
            )
        if history:
            subprocess.run(
                [
                    str(python),
                    str(Path(__file__).with_name("seed_history.py")),
                    str(run_dir / "portfolio.sqlite"),
                ],
                env=environment(run_dir),
                cwd=ROOT,
                check=True,
            )
        config = vite_config(run_dir, state["api_port"])

        def uvicorn(port):
            return [
                str(python),
                "-m",
                "uvicorn",
                "api_main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--no-access-log",
            ]

        commands = [("api", uvicorn(state["api_port"]))]
        if google:
            commands.append(
                (
                    "google_stub",
                    [
                        str(python),
                        str(Path(__file__).with_name("google_stub.py")),
                        str(state["stub_port"]),
                        GOOGLE_CLIENT_ID,
                        client_secret,
                        api_environment["PORTFOLIO_PUBLIC_ORIGIN"]
                        + "/api/auth/google/callback",
                        GOOGLE_OWNER_SUBJECT,
                    ],
                )
            )
        if snaptrade:
            commands.append(
                (
                    "snaptrade_stub",
                    [
                        str(python),
                        str(Path(__file__).with_name("snaptrade_stub.py")),
                        str(state["stub_port"]),
                    ],
                )
            )
        commands += [
            (
                "dashboard",
                [
                    "node",
                    str(vite),
                    "--config",
                    str(config),
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(state["dashboard_port"]),
                    "--strictPort",
                ],
            ),
        ]
        for name, command in commands:
            with (run_dir / f"{name}.log").open("ab") as log:
                process = subprocess.Popen(
                    command,
                    cwd=run_dir if name == "dashboard" else ROOT,
                    env=api_environment if name == "api" else environment(run_dir),
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
            state["processes"].append(
                {"name": name, "pid": process.pid, "stamp": stamp(process.pid)}
            )
            (run_dir / "state.json").write_text(json.dumps(state, indent=2) + "\n")
        deadline = time.monotonic() + 30
        while True:
            try:
                api = doctor(state, before_setup=True)
                break
            except (OSError, RuntimeError, ValueError, StopIteration):
                if (
                    any(not stamp(item["pid"]) for item in state["processes"])
                    or time.monotonic() > deadline
                ):
                    raise RuntimeError(
                        "Verification services failed readiness; see retained logs."
                    ) from None
                time.sleep(0.3)
        if paper:
            prepare_paper(api, paper_credentials)
            doctor(state)
        print(f"DASHBOARD_URL=http://127.0.0.1:{state['dashboard_port']}")
        print(
            "Ready: Alpaca PAPER only, trading permitted for up to one share and $500."
            if paper
            else "Ready: stub Google sign-in, fixture reads, blocked safeguards."
            if google
            else "Ready: fixture reads, fake execution, blocked safeguards."
        )
    except Exception as error:
        (evidence_dir / "launch-failure.txt").write_text(
            f"BLOCKED: {type(error).__name__}: {error}\n"
            "Browser verification was not run.\n"
        )
        cleanup(state)
        raise


def main():
    parser = argparse.ArgumentParser(
        description="Isolated fixture or Alpaca-paper dashboard verification."
    )
    commands = parser.add_subparsers(dest="action", required=True)
    launch = commands.add_parser("start")
    mode = launch.add_mutually_exclusive_group()
    mode.add_argument("--history", action="store_true")
    mode.add_argument("--paper", action="store_true")
    mode.add_argument("--google-sign-in", action="store_true")
    mode.add_argument("--snaptrade-setup", action="store_true")
    for action in ("doctor", "cleanup"):
        commands.add_parser(action).add_argument("run_dir", type=Path)
    paper_credentials = None
    try:
        args = parser.parse_args()
        if args.action == "start" and args.paper:
            paper_credentials = {name: os.environ.get(name, "") for name in PAPER_KEYS}
    finally:
        for name in PAPER_KEYS:
            with suppress(KeyError):
                del os.environ[name]
    if args.action == "start":
        extra = {"snaptrade": True} if args.snaptrade_setup else {}
        start(args.history, paper_credentials, args.google_sign_in, **extra)
    elif args.action == "doctor":
        doctor(load(args.run_dir))
        print("Doctor passed: processes, port ownership, API, proxy and safeguards.")
    else:
        cleanup(load(args.run_dir))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"Verification failed: {error}", file=sys.stderr)
        raise SystemExit(1)
