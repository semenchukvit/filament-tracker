#!/usr/bin/env python3
"""One-spool write test for the Bambu Filament Library.

Takes 1 g off ONE spool's remaining weight, waits for you to check Bambu
Handy, then puts the original value back. A full copy of the spool record
is saved first to ~/bambu_probe/write_test_backup.json.

The update is a PUT of the whole spool record (that is how Bambu Studio and
bambu-cli do it), so every other field - slot binding included - is sent
back unchanged.

Usage:  python3 bambu_write_test.py [spool_id]
Default spool: 22534596 (SUNLU PLA Matte, orange, AMS slot 1).
"""

import getpass
import json
import os
import sys
import urllib.error
import urllib.request

API = "https://api.bambulab.com"
FIL = "/v1/design-user-service/my/filament/v2"
UA = "filament-tracker-selfhosted-probe/1.0"
OUT = os.path.expanduser("~/bambu_probe")
SPOOL_ID = int(sys.argv[1]) if len(sys.argv) > 1 else 22534596


def call(method, path, token=None, body=None):
    headers = {"User-Agent": UA, "Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = r.read().decode()
            return r.status, (json.loads(raw) if raw.strip() else {})
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, {"_raw": raw[:300]}


def login():
    email = input("Bambu email: ").strip()
    password = getpass.getpass("Bambu password (hidden): ")
    st, d = call("POST", "/v1/user-service/user/login", body={"account": email, "password": password})
    if d.get("accessToken"):
        return d["accessToken"]
    if d.get("loginType") == "verifyCode":
        call("POST", "/v1/user-service/user/sendemail/code", body={"email": email, "type": "codeLogin"})
        code = input("Bambu emailed you a code. Enter it: ").strip()
        st, d = call("POST", "/v1/user-service/user/login", body={"account": email, "code": code})
        if d.get("accessToken"):
            return d["accessToken"]
    sys.exit(f"Login failed (HTTP {st}): {d.get('error') or d.get('message') or d}")


def get_spool(token):
    st, d = call("GET", FIL + "?offset=0&limit=200", token)
    if st != 200:
        sys.exit(f"Could not read the library (HTTP {st}): {d}")
    for s in d.get("hits") or []:
        if s.get("id") == SPOOL_ID:
            return s
    sys.exit(f"Spool {SPOOL_ID} not found in the library.")


def show(s, label):
    print(f"{label}: {s.get('filamentVendor')} {s.get('filamentName')} {s.get('color')} | "
          f"remaining {s.get('netWeight')} g of {s.get('totalNetWeight')} g | "
          f"slot {s.get('slotId') or '-'} | in printer {s.get('inPrinter')}")


def put(token, record):
    st, d = call("PUT", FIL, token, record)
    print(f"  PUT -> HTTP {st} {json.dumps(d, ensure_ascii=False)[:200] if d else ''}")
    return st


def main():
    token = login()
    original = get_spool(token)
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "write_test_backup.json"), "w") as f:
        json.dump(original, f, indent=2, ensure_ascii=False)
    show(original, "Before")

    old = original["netWeight"]
    test = dict(original, netWeight=old - 1)
    print(f"\nWriting {old - 1} g …")
    if put(token, test) >= 300:
        sys.exit("Bambu refused the write. Nothing was changed.")
    after = get_spool(token)
    show(after, "After ")
    changed = after.get("netWeight") == old - 1
    kept = all(after.get(k) == original.get(k) for k in ("slotId", "devId", "amsSn", "color", "filamentId"))
    print(f"\n  Weight changed: {'YES' if changed else 'NO'} | other fields kept: {'YES' if kept else 'NO'}")

    input(f"\nNow open Bambu Handy -> Filament Library and check this spool shows {old - 1} g.\n"
          "Then come back here and press Enter to put it back to the original value… ")

    print(f"Restoring {old} g …")
    put(token, dict(after, netWeight=old))
    show(get_spool(token), "Restored")
    print("\nDone. Backup of the original record: ~/bambu_probe/write_test_backup.json")


if __name__ == "__main__":
    main()
