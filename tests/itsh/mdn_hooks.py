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
3. With the hook discarding, the receipt is reported as sent and nothing is
   delivered.
4. With the hook adding a header and changing the sender, the delivered
   receipt carries the header, and the recipient's Sieve script sees the new
   sender as the envelope sender.
5. In one `MDN/send` of two receipts, where the hook changes the sender of the
   first only, the hook sees the second with the account's own address as the
   sender.
6. A read receipt that EWS sends when a message is marked as read runs the
   hook too, and a rejecting hook stops it. Exchange is on for this case only.

Each case fails on stock 1.3.2, and 5 also fails without the sender reset.
"""

from __future__ import annotations

import http.server
import json
import os
import re
import threading
import time

import common
from common import check
from exchange import ews, response_classes

DOMAIN = "example.org"
HOOK_PORT = int(os.environ.get("HOOK_PORT", "18025"))
USING = ["urn:ietf:params:jmap:core", "urn:ietf:params:jmap:mail",
         "urn:ietf:params:jmap:submission", "urn:ietf:params:jmap:mdn"]

CHANGED_SENDER = f"bounces@{DOMAIN}"
FLAG = "$changedsender"
# Marks the receipts whose envelope sender is CHANGED_SENDER.
SIEVE = f"""require ["envelope", "imap4flags"];
if envelope :is "from" "{CHANGED_SENDER}" {{ addflag "{FLAG}"; }}
"""

received: list[dict] = []
verdict = {"action": "accept"}
# Replies for the next hook calls, in order, before falling back to verdict.
replies: list[dict] = []


class Hook(http.server.BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        received.append(json.loads(body))
        reply = json.dumps(replies.pop(0) if replies else verdict).encode()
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
        self.login = (self.address, password)
        _, session = common.http("GET", "/jmap/session", auth=self.auth)
        self.id = json.loads(session)["primaryAccounts"]["urn:ietf:params:jmap:mail"]

    def call(self, method: str, args: dict) -> dict:
        return common.jmap(method, {"accountId": self.id, **args}, auth=self.auth, using=USING)

    def activate_sieve(self, script: str) -> None:
        status, body = common.http("POST", f"/jmap/upload/{self.id}/", script.encode(),
                                   auth=self.auth, headers={"Content-Type": "application/sieve"})
        if status not in (200, 201):
            raise SystemExit(f"upload: HTTP {status}: {body}")
        result = common.jmap("SieveScript/set", {
            "accountId": self.id,
            "create": {"s": {"name": "acceptance", "blobId": json.loads(body)["blobId"]}},
            "onSuccessActivateScript": "#s",
        }, auth=self.auth, using=["urn:ietf:params:jmap:core", "urn:ietf:params:jmap:sieve"])
        if "s" not in (result.get("created") or {}):
            raise SystemExit(f"SieveScript/set: {result.get('notCreated')}")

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
        # Exchange sends a receipt on its own only to the return path.
        "header:Return-Path:asRaw": f" <{sender.address}>",
        "bodyValues": {"b": {"value": "please confirm"}},
        "textBody": [{"partId": "b", "type": "text/plain"}],
    }}})
    if "e" not in (created.get("created") or {}):
        raise SystemExit(f"Email/set: {created.get('notCreated')}")
    return created["created"]["e"]["id"]


def send_receipts(reader: Account, email_ids: dict[str, str]) -> dict:
    """Send one read receipt per (creation id, email id) in one MDN/send."""
    disposition = {"actionMode": "manual-action", "sendingMode": "mdn-sent-manually",
                   "type": "displayed"}
    return reader.call("MDN/send", {
        "identityId": reader.identity(),
        "send": {key: {"forEmailId": email_id, "disposition": disposition}
                 for key, email_id in email_ids.items()},
        "onSuccessUpdateEmail": {f"#{key}": {"keywords/$mdnsent": True} for key in email_ids},
    })


def send_receipt(reader: Account, email_id: str) -> dict:
    return send_receipts(reader, {"k": email_id})


def latest(account: Account) -> dict:
    """The most recently received email, with its keywords and X-Hook-Mark."""
    ids = account.call("Email/query", {"sort": [{"property": "receivedAt",
                                                 "isAscending": False}],
                                       "limit": 1})["ids"]
    return account.call("Email/get", {"ids": ids,
                                      "properties": ["keywords", "header:X-Hook-Mark:asText"]}
                        )["list"][0]


def emails(account: Account) -> int:
    return account.call("Email/query", {"calculateTotal": True})["total"]


def delivered(account: Account, count: int, wait: float) -> bool:
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if emails(account) >= count:
            return True
        time.sleep(0.5)
    return emails(account) >= count


def mark_read_over_ews(reader: Account) -> list[str]:
    """Mark the only email in reader's inbox as read; return the response classes."""
    _, found = ews(reader.login, '<m:FindItem Traversal="Shallow">'
                                 "<m:ItemShape><t:BaseShape>IdOnly</t:BaseShape></m:ItemShape>"
                                 '<m:ParentFolderIds><t:DistinguishedFolderId Id="inbox"/>'
                                 "</m:ParentFolderIds></m:FindItem>")
    item = re.search(r"<t:ItemId [^>]*?/?>", found)
    if item is None:
        raise SystemExit(f"FindItem: {found[:500]}")
    item_id = item.group(0).rstrip("/>") + "/>"
    _, body = ews(reader.login, '<m:UpdateItem MessageDisposition="SaveOnly" '
                                'ConflictResolution="AlwaysOverwrite" '
                                'SuppressReadReceipts="false">'
                                f"<m:ItemChanges><t:ItemChange>{item_id}<t:Updates>"
                                '<t:SetItemField><t:FieldURI FieldURI="message:IsRead"/>'
                                "<t:Message><t:IsRead>true</t:IsRead></t:Message>"
                                "</t:SetItemField></t:Updates></t:ItemChange></m:ItemChanges>"
                                "</m:UpdateItem>")
    return response_classes(body)


def main() -> None:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", HOOK_PORT), Hook)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    hook = common.create("MtaHook", {"url": f"http://127.0.0.1:{HOOK_PORT}/",
                                     "stages": {"data": True}})
    common.reload_settings()
    try:
        reader = Account("mdn-reader")
        sender = Account("mdn-sender")
        sender.activate_sieve(SIEVE)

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
            stage = seen[0].get("context", {}).get("stage")
            check(stage == "data", f"the hook runs at the DATA stage: {stage}")
        check(delivered(sender, 1, 15), "the accepted receipt is delivered")
        check(FLAG not in latest(sender).get("keywords", {}),
              "the accepted receipt keeps its null envelope sender")

        # 2. The hook rejects: the receipt is not sent and not delivered.
        verdict["action"] = "reject"
        before = len(received)
        email_id = asks_for_receipt(reader, sender)
        result = send_receipt(reader, email_id)
        check("k" in (result.get("notSent") or {}) and not result.get("sent"),
              f"rejected receipt is reported as not sent: sent {result.get('sent')}")
        check(len(received) == before + 1, "the hook was asked about the rejected receipt")
        check(not delivered(sender, 2, 5), "the rejected receipt is not delivered")

        # 3. The hook discards: the receipt is reported as sent, not delivered.
        verdict["action"] = "discard"
        result = send_receipt(reader, asks_for_receipt(reader, sender))
        check("k" in (result.get("sent") or {}),
              f"discarded receipt is reported as sent: notSent {result.get('notSent')}")
        check(not delivered(sender, 2, 5), "the discarded receipt is not delivered")

        # 4. The hook adds a header and changes the sender.
        verdict["action"] = "accept"
        replies.append({"action": "accept", "modifications": [
            {"type": "addHeader", "name": "X-Hook-Mark", "value": "seen"},
            {"type": "changeFrom", "value": CHANGED_SENDER},
        ]})
        result = send_receipt(reader, asks_for_receipt(reader, sender))
        check("k" in (result.get("sent") or {}),
              f"modified receipt is sent: notSent {result.get('notSent')}")
        check(delivered(sender, 2, 15), "the modified receipt is delivered")
        email = latest(sender)
        check((email.get("header:X-Hook-Mark:asText") or "").strip() == "seen",
              f"the delivered receipt carries the added header: "
              f"{email.get('header:X-Hook-Mark:asText')}")
        check(FLAG in email.get("keywords", {}),
              f"the delivered receipt has the changed envelope sender: {email.get('keywords')}")

        # 5. A change of sender applies to its own receipt only.
        replies.append({"action": "accept", "modifications": [
            {"type": "changeFrom", "value": CHANGED_SENDER}]})
        before = len(received)
        result = send_receipts(reader, {"a": asks_for_receipt(reader, sender),
                                        "b": asks_for_receipt(reader, sender)})
        check(sorted(result.get("sent") or {}) == ["a", "b"],
              f"both receipts in one MDN/send are sent: notSent {result.get('notSent')}")
        senders = [(r.get("envelope") or {}).get("from", {}).get("address")
                   for r in received[before:]]
        check(len(senders) == 2 and senders[1] == reader.address.lower(),
              f"the second receipt's hook call sees the account's own address: {senders}")

        # 6. A receipt sent over EWS.
        common.update_singleton("Exchange", {"enable": True})
        common.reload_settings()
        for action in ("accept", "reject"):
            verdict["action"] = action
            ews_reader, ews_sender = Account("ews-reader"), Account("ews-sender")
            asks_for_receipt(ews_reader, ews_sender)
            before = len(received)
            classes = mark_read_over_ews(ews_reader)
            check(classes == ["Success"], f"EWS marks the message as read: {classes}")
            logins = [(r.get("context", {}).get("sasl") or {}).get("login")
                      for r in received[before:]]
            check(logins == [ews_reader.address],
                  f"the hook sees the EWS receipt from the reader's login: {logins}")
            if action == "accept":
                check(delivered(ews_sender, 1, 15), "the accepted EWS receipt is delivered")
            else:
                check(not delivered(ews_sender, 1, 5), "the rejected EWS receipt is not delivered")
    finally:
        common.jmap("x:MtaHook/set", {"destroy": [hook["id"]]})
        common.update_singleton("Exchange", {"enable": False})
        common.reload_settings()
        server.shutdown()
    common.finish()


if __name__ == "__main__":
    main()
