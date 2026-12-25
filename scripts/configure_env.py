"""Change lines in .env."""

import os

from state import ENV_FILE


def write(**changes):
    """Set values. None removes one."""
    lines = [line for line in ENV_FILE.read_text().splitlines() if line.split("=", 1)[0] not in changes]
    lines += [f"{key}={value}" for key, value in changes.items() if value is not None]
    new = ENV_FILE.with_name(".env.new")
    with open(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as file:
        file.write("\n".join(lines) + "\n")
    new.replace(ENV_FILE)
