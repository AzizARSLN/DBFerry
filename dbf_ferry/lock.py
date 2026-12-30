"""Exe acilis sifresi: sabit kisim + '+' + gunun tarihi (GGAAYYYY).

Sabit kisim hicbir yerde duz metin durmaz. Derleme sirasinda yalnizca tuzlu ozeti
exe'nin icine konur; ozet dosyasi (exe-lock.json) surum kontrolune girmez.

    python -m dbf_ferry.lock exe-lock.json      # sifrenin sabit kismini belirle
"""

import hashlib
import hmac
import json
import os
import sys
import time

FILE_NAME = "exe-lock.json"
ROUNDS = 600000
TRIES = 3


def _digest(secret, salt, rounds):
    return hashlib.pbkdf2_hmac("sha256", secret.encode("utf-8"), bytes.fromhex(salt), rounds).hex()


def create(path, secret):
    salt = os.urandom(16).hex()
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"salt": salt, "rounds": ROUNDS, "hash": _digest(secret, salt, ROUNDS)}, fh)


def load():
    """Exe'ye gomulu kilit; kaynak koddan calisirken ya da kilitsiz derlemede None."""
    path = os.path.join(getattr(sys, "_MEIPASS", ""), FILE_NAME)
    if not getattr(sys, "frozen", False) or not os.path.isfile(path):
        return None
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def matches(lock, typed, now=None):
    suffix = "+" + time.strftime("%d%m%Y", now or time.localtime())
    secret = typed[:-len(suffix)] if typed.endswith(suffix) else ""
    return hmac.compare_digest(_digest(secret, lock["salt"], lock["rounds"]), lock["hash"]) and bool(secret)


def ask(prompt):
    """Sifreyi yildizla gostererek okur."""
    sys.stdout.write(prompt)
    sys.stdout.flush()
    if os.name != "nt" or not sys.stdin.isatty():
        line = sys.stdin.readline()
        if not line:
            raise EOFError
        return line.rstrip("\r\n")
    import msvcrt
    typed = ""
    while True:
        ch = msvcrt.getwch()
        if ch in "\r\n":
            print()
            return typed
        if ch == "\x03":
            raise KeyboardInterrupt
        if ch in "\x00\xe0":            # ok ve islev tuslari iki parcadir
            msvcrt.getwch()
        elif ch == "\b":
            if typed:
                typed = typed[:-1]
                sys.stdout.write("\b \b")
        elif ch >= " ":
            typed += ch
            sys.stdout.write("*")
        sys.stdout.flush()


def unlock():
    """Kilit yoksa ya da sifre dogruysa True."""
    lock = load()
    if lock is None:
        return True
    try:
        for left in range(TRIES - 1, -1, -1):
            if matches(lock, ask("  Sifre: ")):
                return True
            time.sleep(1)
            print("  Sifre yanlis." + (" Kalan deneme: %d" % left if left else ""))
    except (EOFError, KeyboardInterrupt):
        print()
    return False


if __name__ == "__main__":
    first = ask("Sifrenin sabit kismi (tarih haric): ")
    if not first:
        sys.exit("Bos sifre olmaz.")
    create(sys.argv[1] if len(sys.argv) > 1 else FILE_NAME, first)
    print("Kaydedildi.")
