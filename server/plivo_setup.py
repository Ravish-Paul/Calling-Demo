"""Manage the Plivo side of the phone integration (Plivo Audio Streaming).

Commands (run from ``server/``)::

    uv run plivo_setup.py --status
        Show PLIVO_FROM_NUMBER's current Plivo app and the Calling-Agent app.

    uv run plivo_setup.py --point +91911409330629
        Create/update the "Calling-Agent" Plivo app with answer URL
        ``https://<PUBLIC_HOST>/plivo/answer`` (hangup URL ``/plivo/hangup``)
        and route the given number to it
        (inbound calls then reach the bot). Prints the previous app ID so you can
        restore it with ``--restore``.

    uv run plivo_setup.py --sync
        Only update the "Calling-Agent" app's answer/hangup URLs to the current
        PUBLIC_HOST (run this whenever the public URL changes).

    uv run plivo_setup.py --restore <old_app_id> [--number <number>]
        Put the number back on its previous Plivo app (detach the bot).

Environment (read from ``.env``): ``PLIVO_AUTH_ID``, ``PLIVO_AUTH_TOKEN``,
``PLIVO_FROM_NUMBER`` and ``PUBLIC_HOST`` (or ``PUBLIC_URL``). When no public host
is set, the https tunnel of a local ngrok agent (``http://127.0.0.1:4040/api/tunnels``)
is used, so these commands work while ``run_phone.ps1`` is running.
"""

import argparse
import os
import re
import sys

import httpx
from dotenv import load_dotenv

load_dotenv(override=True)

APP_NAME = "Calling-Agent"


def digits(number: str) -> str:
    number = re.sub(r"\D", "", number)
    if len(number) == 10:
        number = "91" + number
    elif len(number) == 11 and number.startswith("0"):
        number = "91" + number[1:]
    return number


def public_host(value: str) -> str:
    host = value.strip()
    if "://" in host:
        host = host.split("://", 1)[1]
    return host.rstrip("/")


def detect_ngrok_host() -> str:
    """Hostname of a local ngrok https tunnel (the one on port 8000 first), or ``""``."""
    try:
        response = httpx.get("http://127.0.0.1:4040/api/tunnels", timeout=2)
        tunnels = response.json().get("tunnels") or []
    except Exception:
        return ""
    https_tunnels = [t for t in tunnels if str(t.get("public_url", "")).startswith("https://")]
    port_8000 = [
        t
        for t in https_tunnels
        if str((t.get("config") or {}).get("addr", "")).rstrip("/").endswith(":8000")
    ]
    tunnel = (port_8000 or https_tunnels or [None])[0]
    if not tunnel:
        return ""
    return public_host(str(tunnel.get("public_url", "")))


class Plivo:
    def __init__(self, auth_id: str, auth_token: str):
        self.base = f"https://api.plivo.com/v1/Account/{auth_id}"
        self.client = httpx.Client(auth=(auth_id, auth_token), timeout=30)

    def get(self, path: str):
        r = self.client.get(self.base + path)
        r.raise_for_status()
        return r.json()

    def post(self, path: str, payload: dict):
        r = self.client.post(self.base + path, json=payload)
        if r.status_code >= 400:
            raise RuntimeError(f"Plivo {path} failed ({r.status_code}): {r.text}")
        return r.json()

    def list_apps(self) -> list[dict]:
        return self.get("/Application/").get("objects") or []

    def find_app(self, name: str) -> dict | None:
        for app in self.list_apps():
            if app.get("app_name") == name:
                return app
        return None

    def number(self, number: str) -> dict:
        return self.get(f"/Number/{number}/")

    def ensure_bot_app(self, answer_url: str, hangup_url: str = "") -> dict:
        app = self.find_app(APP_NAME)
        payload = {
            "answer_url": answer_url,
            "answer_method": "POST",
            "hangup_url": hangup_url,
            "hangup_method": "POST",
        }
        if app is None:
            result = self.post("/Application/", {"app_name": APP_NAME, **payload})
            app_id = result["app_id"]
            return self.get(f"/Application/{app_id}/")
        app_id = app["app_id"]
        self.post(f"/Application/{app_id}/", payload)
        return self.get(f"/Application/{app_id}/")


def require(name: str, value: str) -> str:
    if not value:
        print(f"Missing {name} in environment/.env", file=sys.stderr)
        raise SystemExit(2)
    return value


def main() -> int:
    parser = argparse.ArgumentParser(description="Set up Plivo inbound calls for the bot")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--status", action="store_true", help="show number and apps")
    group.add_argument("--point", metavar="NUMBER", help="route this number to the bot app")
    group.add_argument("--sync", action="store_true", help="update bot app answer URL")
    group.add_argument("--restore", metavar="APP_ID", help="route the number back to APP_ID")
    parser.add_argument(
        "--number",
        default=os.getenv("PLIVO_FROM_NUMBER", ""),
        help="number for --restore (default: PLIVO_FROM_NUMBER)",
    )
    args = parser.parse_args()

    auth_id = require("PLIVO_AUTH_ID", os.getenv("PLIVO_AUTH_ID", ""))
    auth_token = require("PLIVO_AUTH_TOKEN", os.getenv("PLIVO_AUTH_TOKEN", ""))
    plivo = Plivo(auth_id, auth_token)

    if args.status:
        number = digits(require("PLIVO_FROM_NUMBER", os.getenv("PLIVO_FROM_NUMBER", "")))
        info = plivo.number(number)
        app_id = str(info.get("application") or "").rstrip("/").split("/")[-1] or None
        print(f"Number {number}: app_id={app_id}")
        for app in plivo.list_apps():
            marker = " <-- PLIVO_FROM_NUMBER" if app.get("app_id") == app_id else ""
            print(
                f"  app {app.get('app_id')}: name={app.get('app_name')!r} "
                f"answer_url={app.get('answer_url')}{marker}"
            )
        return 0

    if args.restore:
        number = digits(require("PLIVO_FROM_NUMBER / --number", args.number))
        plivo.post(f"/Number/{number}/", {"app_id": args.restore})
        print(f"Number {number} routed back to app {args.restore}")
        return 0

    configured_host = os.getenv("PUBLIC_HOST") or os.getenv("PUBLIC_URL") or ""
    host = public_host(configured_host) or detect_ngrok_host()
    require("PUBLIC_HOST / PUBLIC_URL (or a running ngrok tunnel)", host)
    answer_url = f"https://{host}/plivo/answer"
    hangup_url = f"https://{host}/plivo/hangup"
    app = plivo.ensure_bot_app(answer_url, hangup_url)
    print(
        f"Bot app '{APP_NAME}': app_id={app['app_id']} answer_url={app['answer_url']} "
        f"hangup_url={app.get('hangup_url')}"
    )

    if args.sync:
        return 0

    number = digits(require("--point / PLIVO_FROM_NUMBER", args.point))
    info = plivo.number(number)
    old_app = str(info.get("application") or "").rstrip("/").split("/")[-1] or None
    print(f"Number {number}: previous app_id={old_app}")
    plivo.post(f"/Number/{number}/", {"app_id": app["app_id"]})
    print(f"Number {number} now routes inbound calls to the bot (app {app['app_id']})")
    if old_app:
        print(f"To restore: uv run plivo_setup.py --restore {old_app} --number {number}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
