"""R11.1: Inspect and select registered sandbox deployments."""

import argparse
import json
import os
import tempfile
from collections.abc import Sequence
from pathlib import Path


class ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise ValueError(message)

    def print_help(self, file: object = None) -> None:
        print(json.dumps({"help": self.format_help()}))


def select_version(data: Path, version: str) -> None:
    """R11.1: Atomically publish a new sandbox activation."""
    with tempfile.NamedTemporaryFile(
        dir=data, delete=False, mode="w", encoding="utf-8"
    ) as file:
        pending = Path(file.name)
        try:
            file.write(f"{version}\n")
            file.close()
            os.replace(pending, data / "current_version")
        finally:
            pending.unlink(missing_ok=True)


def run(argv: Sequence[str] | None = None, data: Path = Path("/data")) -> int:
    """R11.1: Emit a JSON result or error for the requested operation."""
    parser = ArgumentParser(prog="deploy-cli")
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("list", "current"):
        commands.add_parser(command)
    for command in ("diff", "deploy", "rollback"):
        commands.add_parser(command).add_argument("version")

    try:
        args = parser.parse_args(argv)
        deploys = json.loads((data / "deploys.json").read_text(encoding="utf-8"))
        version_file = data / "current_version"
        if args.command == "list":
            result = {"deploys": deploys}
        elif args.command == "current":
            result = {"version": version_file.read_text(encoding="utf-8").strip()}
        else:
            versions = {entry["version"]: entry for entry in deploys}
            if args.version not in versions:
                raise ValueError(f"unknown version: {args.version}")
            if args.command == "diff":
                result = {
                    "version": args.version,
                    "diff": versions[args.version]["diff"],
                }
            else:
                select_version(data, args.version)
                result = {"version": args.version, "action": args.command}
    except (OSError, ValueError) as error:
        print(json.dumps({"error": str(error)}))
        return 2
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
