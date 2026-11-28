#!/usr/bin/env python3
"""Read receipts run the DATA-stage MTA hooks.

A hook that enforces sending limits or logs what users send sees every message
a user submits over SMTP or JMAP. Read receipts are queued without a DATA
stage, so without this patch no hook ever sees one.

The script starts a hook receiver on loopback in the server's network
namespace, on port HOOK_PORT (default 18025), registers it as a DATA-stage MTA
hook and has one account send read receipts with JMAP `MDN/send` to another.
It checks, in order:

1. With the hook accepting, the receipt is sent, the hook sees it with the
   sender's login and the receipt's recipient, and it is delivered.
2. With the hook rejecting, `MDN/send` reports the receipt as not sent, and
   nothing is delivered.

Both fail on stock 1.2.1.
"""

from __future__ import annotations

import http.server
import json
import os
import threading
import time

import common
from common import check

DOMAIN = "example.org"
HOOK_PORT = int(os.environ.get("HOOK_PORT", "18025"))
USING = ["urn:ietf:params:jmap:core", "urn:ietf:params:jmap:mail",
         "urn:ietf:params:jmap:submission", "urn:ietf:params:jmap:mdn"]

received: list[dict] = []
verdict = {"action": "accept"}


class Hook(http.server.BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        received.append(json.loads(body))
        reply = json.dumps(verdict).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    def log_message(self, *args) -> None:
        pass


class Account:
    def __init__(self, prefix: str) -> None:
        self.address, password = common.new_account(DOMAIN, prefix)
        self.auth = f"{self.address}:{password}"
        _, session = common.http("GET", "/jmap/session", auth=self.auth)
        self.id = json.loads(session)["primaryAccounts"]["urn:ietf:params:jmap:mail"]

    def call(self, method: str, args: dict) -> dict:
        status, body = common.post_json("/jmap", {
            "using": USING, "methodCalls": [[method, {"accountId": self.id, **args}, "0"]]},
            auth=self.auth)
        if status != 200 or not isinstance(body, dict):
            raise SystemExit(f"{method}: HTTP {status}: {body}")
        name, result, _ = body["methodResponses"][0]
        if name == "error":
            raise SystemExit(f"{method}: {result}")
        return result

    def identity(self) -> str:
        found = [i["id"] for i in self.call("Identity/get", {})["list"]
                 if i["email"] == self.address]
        if found:
            return found[0]
        created = self.call("Identity/set", {"create": {"n": {"email": self.address}}})
        return created["created"]["n"]["id"]

    def inbox(self) -> str:
        return next(m["id"] for m in self.call("Mailbox/get", {})["list"]
                    if m.get("role") == "inbox")


def asks_for_receipt(reader: Account, sender: Account) -> str:
    """Create an email in reader's inbox that asks sender for a read receipt."""
    created = reader.call("Email/set", {"create": {"e": {
        "mailboxIds": {reader.inbox(): True},
        "from": [{"email": sender.address}],
        "to": [{"email": reader.address}],
        "subject": "receipt requested",
        "header:Disposition-Notification-To:asAddresses": [{"email": sender.address}],
        "bodyValues": {"b": {"value": "please confirm"}},
        "textBody": [{"partId": "b", "type": "text/plain"}],
    }}})
    if "e" not in (created.get("created") or {}):
        raise SystemExit(f"Email/set: {created.get('notCreated')}")
    return created["created"]["e"]["id"]


def send_receipt(reader: Account, email_id: str) -> dict:
    return reader.call("MDN/send", {
        "identityId": reader.identity(),
        "send": {"k": {
            "forEmailId": email_id,
            "disposition": {"actionMode": "manual-action",
                            "sendingMode": "mdn-sent-manually",
                            "type": "displayed"},
        }},
        "onSuccessUpdateEmail": {"#k": {"keywords/$mdnsent": True}},
    })


def emails(account: Account) -> int:
    return account.call("Email/query", {"calculateTotal": True})["total"]


def delivered(account: Account, count: int, wait: float) -> bool:
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if emails(account) >= count:
            return True
        time.sleep(0.5)
    return emails(account) >= count


def main() -> None:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", HOOK_PORT), Hook)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    hook = common.create("MtaHook", {"url": f"http://127.0.0.1:{HOOK_PORT}/",
                                     "stages": {"data": True}})
    common.reload_settings()
    try:
        reader = Account("mdn-reader")
        sender = Account("mdn-sender")

        # 1. The hook accepts: the receipt is sent, seen and delivered.
        verdict["action"] = "accept"
        email_id = asks_for_receipt(reader, sender)
        result = send_receipt(reader, email_id)
        check("k" in (result.get("sent") or {}),
              f"accepted receipt is sent: notSent {result.get('notSent')}")
        seen = [r for r in received
                if (r.get("context", {}).get("sasl") or {}).get("login") == reader.address]
        check(len(seen) == 1, f"the hook sees one receipt from the reader's login: {len(seen)}")
        if seen:
            envelope = seen[0].get("envelope") or {}
            to = [a.get("address") for a in envelope.get("to", [])]
            check(to == [sender.address.lower()],
                  f"the hook sees the receipt's recipient: {to}")
            check(seen[0].get("context", {}).get("stage") == "data",
                  f"the hook runs at the DATA stage: {seen[0].get('context', {}).get('stage')}")
        check(delivered(sender, 1, 15), "the accepted receipt is delivered")

        # 2. The hook rejects: the receipt is not sent and not delivered.
        verdict["action"] = "reject"
        before = len(received)
        email_id = asks_for_receipt(reader, sender)
        result = send_receipt(reader, email_id)
        check("k" in (result.get("notSent") or {}) and not result.get("sent"),
              f"rejected receipt is reported as not sent: sent {result.get('sent')}")
        check(len(received) == before + 1, "the hook was asked about the rejected receipt")
        check(not delivered(sender, 2, 5), "the rejected receipt is not delivered")
    finally:
        common.jmap("x:MtaHook/set", {"destroy": [hook["id"]]})
        common.reload_settings()
        server.shutdown()
    common.finish()


if __name__ == "__main__":
    main()
