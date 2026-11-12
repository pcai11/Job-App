"""Run the API: python -m src.api [--host 127.0.0.1] [--port 8000] [--reload]."""

from __future__ import annotations

import argparse
import ipaddress
import sys

import uvicorn

LOOPBACK_DEFAULT = "127.0.0.1"


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Run the local Job Agent API.")
    parser.add_argument("--host", default=LOOPBACK_DEFAULT)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--reload", action="store_true")
    args = parser.parse_args(argv)

    if not _is_loopback(args.host):
        print(
            f"WARNING: binding to {args.host} exposes your profile and jobs, which "
            "have no authentication, to other machines. Use 127.0.0.1 unless you "
            "fully understand the risk.",
            file=sys.stderr,
        )
    uvicorn.run("src.api.app:app", host=args.host, port=args.port, reload=args.reload)


if __name__ == "__main__":
    main()
