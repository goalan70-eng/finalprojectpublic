"""Operator-provisioned accounts for the authenticated local server."""

import argparse
from contextlib import closing
from dataclasses import dataclass
from getpass import getpass
from hashlib import scrypt
from hmac import compare_digest
import os
from pathlib import Path
import re
import secrets
import sqlite3
from uuid import uuid4

from .authorization import GRADES


def username_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", value):
        raise ValueError("Invalid account name")
    return value.lower()


def password_bytes(value, minimum):
    if not isinstance(value, str) or not minimum <= len(value) <= 256:
        raise ValueError("Invalid password length")
    return value.encode("utf-8")


def password_digest(password, salt):
    return scrypt(password, salt=salt, n=2**15, r=8, p=3, maxmem=64 * 1024**2, dklen=32)


@dataclass(frozen=True)
class Account:
    username: str
    workspace: str
    grade: str
    allow_reader: bool


class AccountStore:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = self.root / "accounts.sqlite3"
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS accounts (
                username TEXT PRIMARY KEY, workspace TEXT NOT NULL UNIQUE,
                grade TEXT NOT NULL CHECK (grade IN ('1','2','3','4','5')),
                allow_reader INTEGER NOT NULL CHECK (allow_reader IN (0,1)),
                salt BLOB NOT NULL, digest BLOB NOT NULL
            )""")

    def add(self, username, password, *, grade="5", allow_reader=False):
        username = username_id(username)
        if grade not in GRADES:
            raise ValueError("Invalid grade")
        salt = secrets.token_bytes(16)
        digest = password_digest(password_bytes(password, 12), salt)
        account = Account(username, uuid4().hex, grade, bool(allow_reader))
        try:
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("INSERT INTO accounts VALUES (?, ?, ?, ?, ?, ?)",
                           (account.username, account.workspace, account.grade, account.allow_reader, salt, digest))
        except sqlite3.IntegrityError as error:
            raise ValueError("Account already exists") from error
        return account

    def verify(self, username, password):
        try:
            username = username_id(username)
            password = password_bytes(password, 1)
        except (ValueError, UnicodeError):
            return None
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)) as db:
            row = db.execute("SELECT workspace, grade, allow_reader, salt, digest FROM accounts WHERE username=?",
                             (username,)).fetchone()
        if row is None:
            salt, expected = bytes(16), bytes(32)
        else:
            salt, expected = row[3:]
        valid = compare_digest(password_digest(password, salt), expected)
        if not valid or row is None:
            return None
        return Account(username, row[0], row[1], bool(row[2]))


def main():
    cli = argparse.ArgumentParser(description="Akasha 계정 만들기")
    cli.add_argument("--workspace-root", type=Path, required=True)
    cli.add_argument("username")
    cli.add_argument("--grade", choices=GRADES, default="5")
    cli.add_argument("--allow-reader", action="store_true")
    args = cli.parse_args()
    password = getpass("비밀번호 (12자 이상): ")
    if password != getpass("비밀번호 확인: "):
        cli.error("비밀번호가 일치하지 않습니다.")
    try:
        account = AccountStore(args.workspace_root).add(args.username, password, grade=args.grade,
                                                        allow_reader=args.allow_reader)
    except (ValueError, OSError, sqlite3.Error) as error:
        cli.error(str(error))
    print(f"{account.username} 계정을 만들었습니다.")


if __name__ == "__main__":
    main()
