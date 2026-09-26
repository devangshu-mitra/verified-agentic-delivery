"""`vad` command line. Subcommands are added as components land."""

import argparse
import sys

from vad import __version__, checks


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="vad", description="Verified Agentic Delivery")
    parser.add_argument("--version", action="version", version=f"vad {__version__}")
    sub = parser.add_subparsers(dest="cmd", required=True)
    check = sub.add_parser("check", help="validate the matrix, evidence ledger, and saturation log")
    check.add_argument("target", nargs="?", default="all", choices=["all", "matrix", "ledger", "saturation"])
    check.add_argument("--root", default=".")
    args = parser.parse_args(argv)
    if args.cmd == "check":
        return checks.run(args.target, args.root)
    return 2


if __name__ == "__main__":
    sys.exit(main())
