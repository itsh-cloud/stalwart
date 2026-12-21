#!/usr/bin/env python3
"""Giving a mailbox of someone else's account a role needs the share right.

Checks that a sharee without the share right may not set a role with Mailbox/set,
on an existing or a new mailbox, with IMAP CREATE or with IMAP SETMETADATA.
Renaming and creating without a role still work, and the owner and a sharee with
the share right may set one.

Every refused case with a free role names one of its own, so none can be refused
because another case took the role.
"""

from __future__ import annotations

import imaplib

import common
import mailbox_sharing as sharing
from common import check

imaplib.Commands.setdefault("SETMETADATA", ("AUTH", "SELECTED"))


def main() -> None:
    address, password = common.new_account(sharing.DOMAIN, "owner")
    login = common.new_account(sharing.DOMAIN, "sharee")
    owner, sharee = f"{address}:{password}", ":".join(login)
    owner_id, sharee_id = common.account_id(owner), common.account_id(sharee)

    def shared(name: str, *rights: str) -> str:
        return sharing.new_mailbox(owner, owner_id, {"name": name, "shareWith": {
            sharee_id: {right: True for right in
                        ("mayReadItems", "mayRename", "mayCreateChild", *rights)}}})

    plain, managed = shared("Plain"), shared("Managed", "mayShare")

    def update(auth: str, mailbox: str, patch: dict) -> str:
        result = sharing.mailbox_set(auth, owner_id, update={mailbox: patch})
        return common.set_error(result, "notUpdated", mailbox) or "ok"

    def create(auth: str, parent: str, **value) -> str:
        result = sharing.mailbox_set(auth, owner_id, create={
            "new": {"name": "Filed", "parentId": parent, **value}})
        if "new" in (result.get("created") or {}):
            sharing.mailbox_set(owner, owner_id, destroy=[result["created"]["new"]["id"]])
            return "ok"
        return common.set_error(result, "notCreated", "new")

    # "sent" belongs to one of the owner's default mailboxes, the others are free.
    for role in ("archive", "sent"):
        got = update(sharee, plain, {"role": role})
        check(got == "forbidden", f"without the share right: setting role {role} is refused: {got}")
    for role in ("memos", "sent"):
        got = create(sharee, plain, role=role)
        check(got == "forbidden",
              f"without the share right: a new mailbox with role {role} is refused: {got}")
    sharing.mailbox_set(owner, owner_id, update={plain: {"role": None}})
    got = update(sharee, plain, {"name": "Renamed", "role": None})
    check(got == "ok", f"without the share right: a rename that repeats the role works: {got}")
    got = create(sharee, plain)
    check(got == "ok", f"without the share right: a new mailbox without a role works: {got}")

    for auth, mailbox, label in ((sharee, managed, "with the share right"),
                                 (owner, plain, "the owner")):
        for role in ("important", None):
            got = update(auth, mailbox, {"role": role})
            check(got == "ok", f"{label}: setting the role to {role} works: {got}")
        got = create(auth, mailbox, role="important")
        check(got == "ok", f"{label}: a new mailbox with a role works: {got}")

    # The same over IMAP.
    imap = imaplib.IMAP4_SSL(common.HOST, common.IMAPS_PORT, ssl_context=common.TLS)
    imap.login(*login)

    def run(want: str, command: str, mailbox: str, arguments: str = "") -> None:
        status, data = imap._simple_command(
            command, f'"Shared Folders/{address}/{mailbox}"{arguments}')
        check(status == want, f"IMAP {command} {mailbox}{arguments}: {status} {data}, want {want}")

    def special_use(value: str) -> str:
        return f" (/private/specialuse {value})"

    run("OK", "CREATE", "Renamed/Plain")
    run("NO", "CREATE", "Renamed/Marked", " (USE (\\Scheduled))")
    run("NO", "SETMETADATA", "Renamed", special_use('"\\\\Snoozed"'))
    run("OK", "SETMETADATA", "Managed", special_use('"\\\\Important"'))
    run("OK", "SETMETADATA", "Managed", special_use("NIL"))
    run("OK", "CREATE", "Managed/Marked", " (USE (\\Important))")
    imap.logout()
    common.finish()


if __name__ == "__main__":
    main()
