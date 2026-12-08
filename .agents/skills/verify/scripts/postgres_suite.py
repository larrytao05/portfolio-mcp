#!/usr/bin/env python3
"""Run the backend suite against a throwaway local Postgres container."""

import os
import secrets
import socket
import subprocess
import sys
import time

IMAGE = os.environ.get("VERIFY_POSTGRES_IMAGE", "mirror.gcr.io/library/postgres:16")


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def main() -> int:
    name = f"portfolio-verify-pg-{secrets.token_hex(4)}"
    password = secrets.token_hex(16)
    port = free_port()
    subprocess.run(
        [
            "docker", "run", "-d", "--rm", "--name", name,
            "-e", f"POSTGRES_PASSWORD={password}",
            "-p", f"127.0.0.1:{port}:5432",
            IMAGE, "-c", "max_connections=300",
        ],
        check=True,
        stdout=subprocess.DEVNULL,
    )  # fmt: skip
    try:
        for _ in range(60):
            ready = subprocess.run(
                ["docker", "exec", name, "pg_isready", "-U", "postgres"],
                capture_output=True,
            )
            if ready.returncode == 0:
                break
            time.sleep(1)
        else:
            raise RuntimeError("Postgres did not become ready")
        time.sleep(1)
        url = f"postgresql://postgres:{password}@127.0.0.1:{port}/postgres"
        environment = {**os.environ, "PORTFOLIO_TEST_POSTGRES_URL": url}
        return subprocess.run(
            ["uv", "run", "pytest", *sys.argv[1:]], env=environment
        ).returncode
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)


if __name__ == "__main__":
    raise SystemExit(main())
