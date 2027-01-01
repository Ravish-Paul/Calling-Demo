"""Place an outbound phone call through Plivo Audio Streaming.

The called phone is connected to this bot: when the person answers, Plivo fetches
``https://<PUBLIC_HOST>/plivo/answer`` (served by ``bot.py``) and streams the call
audio to ``wss://<PUBLIC_HOST>/ws``.

Usage (from ``server/``)::

    uv run plivo_call.py +919876543210
    uv run plivo_call.py 9876543210 --from 911409330629
    uv run plivo_call.py +919876543210 --public-host abc123.ngrok-free.app

Environment (read from ``.env``): ``PLIVO_AUTH_ID``, ``PLIVO_AUTH_TOKEN``,
``PLIVO_FROM_NUMBER`` and ``PUBLIC_HOST`` (or ``PUBLIC_URL``). If no public host is
given, the script uses the https tunnel of a local ngrok agent
(``http://127.0.0.1:4040/api/tunnels``) — the one ``run_phone.ps1`` starts.
"""

import argparse
import os
import re
import sys

import httpx
from dotenv import load_dotenv

load_dotenv(override=True)


def normalize_phone(number: str) -> str:
    """Return digits only, with India's 91 country code added to a 10-digit number."""
    digits = re.sub(r"\D", "", number)
    if len(digits) == 10:
        digits = "91" + digits
    elif len(digits) == 11 and digits.startswith("0"):
        digits = "91" + digits[1:]
    return digits


def public_host(value: str) -> str:
    """Strip a scheme/trailing slash from a public URL or hostname."""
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


def main() -> int:
    parser = argparse.ArgumentParser(description="Call a phone number with the bot (Plivo)")
    parser.add_argument("to", help="destination phone number, e.g. +919876543210")
    parser.add_argument(
        "--from",
        dest="from_number",
        default=os.getenv("PLIVO_FROM_NUMBER", ""),
        help="Plivo number to call from (default: PLIVO_FROM_NUMBER)",
    )
    parser.add_argument(
        "--public-host",
        default=os.getenv("PUBLIC_HOST") or os.getenv("PUBLIC_URL") or "",
        help="public host of this bot, without scheme (default: PUBLIC_HOST, or the local ngrok tunnel)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print the call that would be placed and exit without calling Plivo",
    )
    args = parser.parse_args()

    auth_id = os.getenv("PLIVO_AUTH_ID", "")
    auth_token = os.getenv("PLIVO_AUTH_TOKEN", "")
    host = public_host(args.public_host) or detect_ngrok_host()
    from_number = normalize_phone(args.from_number)
    to_number = normalize_phone(args.to)

    missing = [
        name
        for name, value in (
            ("PLIVO_AUTH_ID", auth_id),
            ("PLIVO_AUTH_TOKEN", auth_token),
            ("PLIVO_FROM_NUMBER / --from", from_number),
            ("PUBLIC_HOST / --public-host (or a running ngrok tunnel)", host),
        )
        if not value
    ]
    if missing:
        print(
            "Missing: " + ", ".join(missing) + ". Start phone mode with .\\run_phone.ps1 first.",
            file=sys.stderr,
        )
        return 2

    answer_url = f"https://{host}/plivo/answer"
    payload = {
        "from": from_number,
        "to": to_number,
        "answer_url": answer_url,
        "answer_method": "POST",
    }
    if args.dry_run:
        print(f"Would call {to_number} from {from_number} with answer URL {answer_url}")
        print(payload)
        return 0

    response = httpx.post(
        f"https://api.plivo.com/v1/Account/{auth_id}/Call/",
        auth=(auth_id, auth_token),
        json=payload,
        timeout=30,
    )
    try:
        body = response.json()
    except ValueError:
        body = response.text
    if response.status_code >= 400:
        print(f"Plivo call failed ({response.status_code}): {body}", file=sys.stderr)
        return 1

    print(f"Calling {to_number} from {from_number} (answer URL: {answer_url})")
    print(f"Plivo response: {body}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
