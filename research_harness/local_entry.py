"""Load the operator's entry secret or create a per-launch verifier for local use."""
from getpass import getpass
import os
from secrets import token_bytes
import sys

from .accounts import password_bytes, password_digest


def _derive(value):
    salt = token_bytes(16)
    return salt, password_digest(password_bytes(value, 16), salt)


def prompt():
    if not sys.stdin.isatty():
        raise ValueError("Set AKASHA_ENTRY_PASSWORD_FILE to an absolute secret file path.")
    while True:
        value = getpass("Set a local Akasha password (16-256 characters): ")
        if 16 <= len(value) <= 256 and value.isprintable() and value == value.strip():
            if value == getpass("Repeat password: "):
                return _derive(value)
        print("Password invalid or does not match. Try again.", file=sys.stderr)


def entry_verifier(*, public):
    from .public_demo import secret
    handoff = os.environ.pop("_AKASHA_LOCAL_VERIFIER", None)
    if public or "AKASHA_ENTRY_PASSWORD_FILE" in os.environ:
        return _derive(secret("AKASHA_ENTRY_PASSWORD_FILE"))
    if handoff is None:
        return prompt()
    data = bytes.fromhex(handoff)
    if len(data) != 48:
        raise ValueError("Invalid local password verifier")
    return data[:16], data[16:]


if __name__ == "__main__":
    # The Windows launcher captures only a salted verifier, never the password.
    if sys.stdout.isatty():
        raise SystemExit("Use deploy/start-chat.ps1 to start Akasha.")
    salt, digest = prompt()
    print((salt + digest).hex())
