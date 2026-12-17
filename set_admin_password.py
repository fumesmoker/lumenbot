"""Set (or change) the admin site login. Run on the server:

    cd /opt/rankbot && .venv/bin/python set_admin_password.py && systemctl restart rankbot

It asks for a username and password (typing is hidden) and saves only a scrypt hash in .env.
"""
import getpass
import re
from pathlib import Path

from admin import hash_password

ENV = Path(__file__).with_name(".env")


def set_env(text: str, key: str, value: str) -> str:
    line = f"{key}={value}"
    if re.search(rf"^{key}=.*$", text, flags=re.M):
        return re.sub(rf"^{key}=.*$", lambda _: line, text, flags=re.M)
    return text.rstrip("\n") + "\n" + line + "\n"


def main():
    user = input("Admin username: ").strip()
    if not re.fullmatch(r"[A-Za-z0-9_.-]{3,32}", user):
        raise SystemExit("Use 3-32 letters, numbers, _ . or -")
    pw = getpass.getpass("New password: ")
    if len(pw) < 10:
        raise SystemExit("Use at least 10 characters.")
    if getpass.getpass("Type it again: ") != pw:
        raise SystemExit("The passwords didn't match.")
    text = ENV.read_text(encoding="utf-8") if ENV.exists() else ""
    text = set_env(set_env(text, "ADMIN_USER", user), "ADMIN_PASS_HASH", hash_password(pw))
    ENV.write_text(text, encoding="utf-8")
    print("Saved. Restart the bot to use it: systemctl restart rankbot")


if __name__ == "__main__":
    main()
