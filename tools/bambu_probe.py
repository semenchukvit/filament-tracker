#!/usr/bin/env python3
"""Read-only probe of your Bambu Cloud account.

Answers two questions before building a remaining-filament sync:
  1. What does the Filament Library (Filament Manager) hold, and in which fields?
  2. Does the printer's AMS state say which library spool sits in which slot?

It only READS. The only POST requests are the login itself and asking the
printer for a status report (MQTT "pushall"). Nothing in your library,
printer or account is changed. The token is never printed or saved.

Results are printed and saved in full to ~/bambu_probe/ for later reading.
"""

import getpass
import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.request

API = "https://api.bambulab.com"
MQTT_HOST = "us.mqtt.bambulab.com"
UA = "filament-tracker-selfhosted-probe/1.0"
OUT = os.path.expanduser("~/bambu_probe")


def call(method, path, token=None, body=None):
    headers = {"User-Agent": UA, "Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = r.read().decode()
            return r.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, {"_raw": raw[:300]}


def save(name, obj):
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, name), "w") as f:
        json.dump(obj, f, indent=2, ensure_ascii=False)


def mask(s):
    s = str(s or "")
    return s[:3] + "…" + s[-3:] if len(s) > 8 else s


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


def section(title):
    print("\n" + "=" * 60 + "\n" + title + "\n" + "=" * 60)


def main():
    token = login()
    print("Logged in.")

    section("1. Printers")
    st, d = call("GET", "/v1/iot-service/api/user/bind", token)
    devices = d.get("devices") or []
    save("devices.json", [{k: v for k, v in x.items() if k != "dev_access_code"} for x in devices])
    print(f"HTTP {st}, {len(devices)} printer(s)")
    for x in devices:
        print(f"  - {x.get('name')} | {x.get('dev_product_name')} | serial {mask(x.get('dev_id'))} | online={x.get('online')}")

    section("2. Filament Library (Filament Manager)")
    st, lib = call("GET", "/v1/design-user-service/my/filament/v2", token)
    save("library.json", lib)
    print(f"HTTP {st}")
    items = None
    if isinstance(lib, dict):
        for key in ("hits", "list", "data", "filaments", "items"):
            if isinstance(lib.get(key), list):
                items = lib[key]
                break
            if isinstance(lib.get(key), dict):
                for k2 in ("hits", "list", "items"):
                    if isinstance(lib[key].get(k2), list):
                        items = lib[key][k2]
                        break
    elif isinstance(lib, list):
        items = lib
    if items is None:
        print("  Could not find a list of spools. Top-level keys:", list(lib)[:20] if isinstance(lib, dict) else type(lib))
    else:
        print(f"  {len(items)} spool(s). Fields of the first one:")
        if items:
            print("   ", sorted(items[0].keys()))
        for it in items[:20]:
            short = {k: it.get(k) for k in it if any(w in k.lower() for w in
                     ("id", "brand", "vendor", "type", "name", "color", "colour", "remain", "weight", "net", "tray", "ams", "slot", "rfid", "uuid", "dev"))}
            print("   -", json.dumps(short, ensure_ascii=False)[:400])

    section("3. Latest print: grams per slot")
    st, t = call("GET", "/v1/user-service/my/tasks?limit=3", token)
    hits = (t or {}).get("hits") or []
    save("tasks.json", hits)
    print(f"HTTP {st}, {len(hits)} task(s)")
    for h in hits[:3]:
        print(f"  - {h.get('title')} | status {h.get('status')} | {h.get('weight')} g | {h.get('startTime')}")
        for m in h.get("amsDetailMapping") or []:
            print("      slot data:", json.dumps(m, ensure_ascii=False)[:300])

    section("4. Live AMS state over cloud MQTT")
    try:
        import paho.mqtt.client as mqtt
    except ImportError:
        print("  paho-mqtt is not installed. Run:  pip install --user paho-mqtt  and start the script again.")
        return
    st, pref = call("GET", "/v1/design-user-service/my/preference", token)
    uid = (pref or {}).get("uid")
    if not uid or not devices:
        print(f"  Skipped (uid found: {bool(uid)}, printers: {len(devices)}).")
        return
    for dev in devices:
        sn = dev.get("dev_id")
        got = {}

        def on_connect(c, u, f, rc, props=None):
            c.subscribe(f"device/{sn}/report")
            c.publish(f"device/{sn}/request", json.dumps({"pushing": {"sequence_id": "0", "command": "pushall"}}))

        def on_message(c, u, msg):
            try:
                p = json.loads(msg.payload)
            except ValueError:
                return
            pr = p.get("print") or {}
            if "ams" in pr or "vt_tray" in pr:
                got.update(pr)

        try:
            c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"probe-{int(time.time())}")
        except AttributeError:
            c = mqtt.Client(client_id=f"probe-{int(time.time())}")
        c.username_pw_set(f"u_{uid}", token)
        c.tls_set(cert_reqs=ssl.CERT_REQUIRED)
        c.on_connect, c.on_message = on_connect, on_message
        print(f"  {dev.get('name')}: connecting, waiting up to 30 s for a status report…")
        try:
            c.connect(MQTT_HOST, 8883, 30)
        except Exception as e:  # noqa: BLE001
            print("  MQTT connection failed:", e)
            continue
        c.loop_start()
        for _ in range(30):
            if got:
                break
            time.sleep(1)
        c.loop_stop()
        c.disconnect()
        if not got:
            print("  No AMS data arrived. The printer may be off, or Bambu ignores this request.")
            continue
        save(f"ams_{mask(sn).replace('…', '_')}.json", {"ams": got.get("ams"), "vt_tray": got.get("vt_tray")})
        units = ((got.get("ams") or {}).get("ams")) or []
        for unit in units:
            for tray in unit.get("tray") or []:
                print(f"   AMS {unit.get('id')} slot {tray.get('id')}:", json.dumps(tray, ensure_ascii=False)[:500])

    print(f"\nDone. Full results are saved in {OUT}/")


if __name__ == "__main__":
    main()
