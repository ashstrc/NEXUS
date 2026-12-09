"""Write a new local Compose environment without echoing credentials."""

import argparse
import os
import secrets
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", nargs="?", type=Path, default=Path(".env"))
    args = parser.parse_args()
    try:
        fd = os.open(args.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        parser.exit(1, "Environment file already exists. It was preserved.\n")

    with os.fdopen(fd, "w", encoding="utf-8") as env:
        env.write(f"NEXUS_POSTGRES_PASSWORD={secrets.token_hex(32)}\n")
        env.write(f"NEXUS_POSTGRES_ADMIN_PASSWORD={secrets.token_hex(32)}\n")
        env.write(f"NEXUS_REDIS_PASSWORD={secrets.token_hex(32)}\n")


if __name__ == "__main__":
    main()
