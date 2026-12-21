#!/usr/bin/env python3
"""Sharing a new mailbox in someone else's account needs the share right.

An owner shares one mailbox with the rights to read it and create children, and
another with the share right as well. The sharee may create child mailboxes under
both, but may give one permissions only under the second, also when the parent is
created in the same request. The permissions are ones the sharee holds itself,
since nobody may grant others.
"""

from __future__ import annotations

import common
from common import check

DOMAIN = "example.org"
USING = ["urn:ietf:params:jmap:core", "urn:ietf:params:jmap:mail",
         "urn:ietf:params:jmap:principals"]


def mailbox_set(auth: str, account: str, **args) -> dict:
    return common.jmap("Mailbox/set", {"accountId": account, **args}, auth=auth, using=USING)


def new_mailbox(auth: str, account: str, value: dict) -> str:
    result = mailbox_set(auth, account, create={"new": value})
    if "new" not in (result.get("created") or {}):
        raise SystemExit(f"Mailbox/set: {result.get('notCreated')}")
    return result["created"]["new"]["id"]


def share_with(auth: str, account: str, mailbox: str) -> dict:
    result = common.jmap("Mailbox/get", {"accountId": account, "ids": [mailbox],
                                         "properties": ["shareWith"]}, auth=auth, using=USING)
    return result["list"][0]["shareWith"] or {}


def main() -> None:
    owner, sharee = (":".join(common.new_account(DOMAIN, name)) for name in ("owner", "sharee"))
    owner_id, sharee_id = common.account_id(owner), common.account_id(sharee)

    def shared(name: str, *rights: str) -> str:
        return new_mailbox(owner, owner_id, {"name": name, "shareWith": {
            sharee_id: {right: True for right in ("mayReadItems", *rights)}}})

    plain = shared("Plain", "mayCreateChild")
    managed = shared("Managed", "mayCreateChild", "mayShare")
    grant = {sharee_id: {"mayReadItems": True}}

    result = mailbox_set(sharee, owner_id, create={
        "child": {"name": "Child", "parentId": plain},
        "shared": {"name": "Shared", "parentId": plain, "shareWith": grant},
        "nested": {"name": "Nested", "parentId": "#child", "shareWith": grant},
    })
    created = result.get("created") or {}
    check("child" in created, "without the share right: a child without permissions is created")
    for key, label in (("shared", "a child"), ("nested", "a child of a new mailbox")):
        error = common.set_error(result, "notCreated", key)
        check(error == "forbidden",
              f"without the share right: {label} with permissions is refused: {error or 'created'}")
    if "child" in created:
        check(share_with(owner, owner_id, created["child"]["id"]) == {},
              "the child it created is shared with nobody")

    result = mailbox_set(sharee, owner_id, create={
        "shared": {"name": "Shared", "parentId": managed, "shareWith": grant}})
    created = result.get("created") or {}
    check("shared" in created, "with the share right: a child with permissions is created: "
          f"{result.get('notCreated')}")
    if "shared" in created:
        check(sharee_id in share_with(owner, owner_id, created["shared"]["id"]),
              "with the share right: the permissions apply")

    result = mailbox_set(owner, owner_id, create={
        "parent": {"name": "Own", "shareWith": grant},
        "child": {"name": "Child", "parentId": "#parent", "shareWith": grant}})
    check(len(result.get("created") or {}) == 2,
          f"the owner shares new mailboxes, nested ones included: {result.get('notCreated')}")
    common.finish()


if __name__ == "__main__":
    main()
