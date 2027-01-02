#!/usr/bin/env python3
"""A new share needs a grantee with an address in one of the owner's domains.

For every way to share (JMAP, DAV `ACL`, IMAP `SETACL`, and EWS folder
permissions and delegates) it checks that:

1. accounts in the owner's domain are accepted, by their primary address or by an
   alias, and so is an account in the domain of one of the owner's aliases
2. an account in another domain is refused with the answer a missing account gets
3. a share with an account that has left the owner's domains since can be changed
   and removed, and others can be added next to it
4. once removed, it cannot be added again

It turns Exchange on for the EWS cases, then off, and `allowDirectoryQueries` in
the Sharing settings on for one DAV case, then off.
"""

from __future__ import annotations

import imaplib
import json
import re
import secrets
from dataclasses import dataclass
from urllib.parse import quote
from xml.sax.saxutils import escape

import common
from common import check
from exchange import ews

HOME, SECOND, AWAY = "example.org", "example.com", "example.net"
ID_ALPHABET = "abcdefghijklmnopqrstuvwxyz792013"
USING = ["urn:ietf:params:jmap:core", "urn:ietf:params:jmap:mail",
         "urn:ietf:params:jmap:calendars", "urn:ietf:params:jmap:contacts",
         "urn:ietf:params:jmap:filenode", "urn:ietf:params:jmap:principals"]
# JMAP type: the properties a new object needs, a right to share and a second one.
JMAP_TYPES = {
    "Mailbox": ({}, "mayReadItems", "mayAddItems"),
    "Calendar": ({}, "mayReadItems", "mayWriteAll"),
    "AddressBook": ({}, "mayRead", "mayWrite"),
    "FileNode": ({"@type": "Directory"}, "mayRead", "mayAddChildren"),
}


@dataclass
class Account:
    address: str
    password: str
    id: str

    @property
    def auth(self) -> str:
        return f"{self.address}:{self.password}"

    @property
    def number(self) -> int:
        """The id as DAV spells it in /dav/pal/_<number>/."""
        value = 0
        for char in self.id:
            value = value * 32 + ID_ALPHABET.index(char)
        return value

    def hide(self, text: str) -> str:
        """text without anything that names this account, to compare answers."""
        for name in (self.address, quote(self.address, safe=""), f"_{self.number}/"):
            text = text.replace(name, "<account>")
        return re.sub(rf"\b{self.id}\b", "<id>", text)


def new_account(domain: str, prefix: str, alias_domain: str | None = None) -> Account:
    name, password = f"{prefix}-{secrets.token_hex(4)}", secrets.token_urlsafe(18)
    created = common.create("Account", {
        "@type": "User", "name": name, "domainId": common.domain_id(domain),
        "credentials": {"0": {"@type": "Password", "secret": password}},
        "aliases": {"0": {"name": name, "domainId": common.domain_id(alias_domain)}}
        if alias_domain else {}})
    return Account(f"{name}@{domain}", password, created["id"])


def admin_account_set(**args) -> None:
    result = common.jmap("x:Account/set", args)
    if result.get("notUpdated") or result.get("notDestroyed"):
        raise SystemExit(f"x:Account/set: {result}")


class Way:
    """One way to share one item. share() and unshare() return "ok" or the refusal."""

    label = ""

    def share(self, account: Account, more: bool = False) -> str:
        """Give account a right, or with more a second one, next to existing shares."""
        raise NotImplementedError

    def unshare(self, account: Account) -> str:
        raise NotImplementedError

    def names(self, account: Account) -> bool:
        """Whether the item's shares, as its owner reads them, name account."""
        raise NotImplementedError


class Jmap(Way):
    def __init__(self, owner: Account, kind: str):
        self.owner, self.kind, self.label = owner, kind, f"JMAP {kind}/set update"
        self.needs, *self.rights = JMAP_TYPES[kind]
        result = self.call("set", create={"new": {
            "name": f"jmap-{secrets.token_hex(4)}", **self.needs}})
        if "new" not in (result.get("created") or {}):
            raise SystemExit(f"{kind}/set: {result.get('notCreated')}")
        self.id = result["created"]["new"]["id"]

    def call(self, method: str, **args) -> dict:
        return common.jmap(f"{self.kind}/{method}", {"accountId": self.owner.id, **args},
                           auth=self.owner.auth, using=USING)

    def update(self, patch: dict) -> str:
        error = (self.call("set", update={self.id: patch}).get("notUpdated") or {}).get(self.id)
        return json.dumps(error) if error else "ok"

    def share(self, account: Account, more: bool = False) -> str:
        return self.update({f"shareWith/{account.id}":
                            {right: True for right in self.rights[:2 if more else 1]}})

    def unshare(self, account: Account) -> str:
        return self.update({f"shareWith/{account.id}": None})

    def names(self, account: Account) -> bool:
        item = self.call("get", ids=[self.id], properties=["shareWith"])["list"][0]
        return account.id in (item["shareWith"] or {})


class JmapWhole(Jmap):
    """As Jmap, sending the whole shareWith instead of a patch of it."""

    def __init__(self, owner: Account, kind: str):
        super().__init__(owner, kind)
        self.label += " of the whole shareWith"
        self.shares: dict[str, dict] = {}

    def update(self, patch: dict) -> str:
        shares = dict(self.shares)
        for path, rights in patch.items():
            account_id = path.split("/")[1]
            shares.pop(account_id, None)
            if rights:
                shares[account_id] = rights
        got = super().update({"shareWith": shares})
        if got == "ok":
            self.shares = shares
        return got


class JmapCreate(Jmap):
    """Shares a new item each time, so it has no share to change or remove."""

    def __init__(self, owner: Account, kind: str):
        super().__init__(owner, kind)
        self.label = f"JMAP {kind}/set create"

    def share(self, account: Account, more: bool = False) -> str:
        result = self.call("set", create={"new": {
            "name": f"shared-{secrets.token_hex(4)}", **self.needs,
            "shareWith": {account.id: {self.rights[0]: True}}}})
        if "new" not in (result.get("created") or {}):
            return json.dumps(result["notCreated"]["new"])
        self.id = result["created"]["new"]["id"]
        return "ok"


class Dav(Way):
    """`ACL`, which always sends the whole list. by_id names accounts by their id."""

    def __init__(self, owner: Account, root: str, by_id: bool = False):
        self.owner, self.by_id = owner, by_id
        self.label = f"DAV ACL on /dav/{root}/ by {'id' if by_id else 'address'}"
        self.path = f"/dav/{root}/{quote(owner.address)}/shared-{secrets.token_hex(4)}/"
        status, body = common.http("MKCOL", self.path, auth=owner.auth)
        if status != 201:
            raise SystemExit(f"MKCOL {self.path}: HTTP {status}: {body!r}")
        self.shares: dict[str, str] = {}

    def acl(self, shares: dict[str, str]) -> str:
        aces = "".join(
            f"<D:ace><D:principal><D:href>{escape(href)}</D:href></D:principal><D:grant>"
            f"{privileges}</D:grant></D:ace>" for href, privileges in shares.items())
        status, body = common.http(
            "ACL", self.path, f'<?xml version="1.0"?><D:acl xmlns:D="DAV:">{aces}</D:acl>'.encode(),
            auth=self.owner.auth, headers={"Content-Type": "application/xml"})
        if status != 200:
            return f"HTTP {status}: {body.decode(errors='replace')}"
        self.shares = shares
        return "ok"

    def href(self, account: Account) -> str:
        name = f"_{account.number}" if self.by_id else quote(account.address)
        return f"/dav/pal/{name}/"

    def share(self, account: Account, more: bool = False) -> str:
        privileges = "<D:privilege><D:read/></D:privilege>"
        if more:
            privileges += "<D:privilege><D:write-content/></D:privilege>"
        return self.acl({**self.shares, self.href(account): privileges})

    def unshare(self, account: Account) -> str:
        return self.acl({href: privileges for href, privileges in self.shares.items()
                         if href != self.href(account)})

    def names(self, account: Account) -> bool:
        status, body = common.http(
            "PROPFIND", self.path, b'<?xml version="1.0"?><D:propfind xmlns:D="DAV:"><D:prop>'
            b"<D:acl/></D:prop></D:propfind>", auth=self.owner.auth,
            headers={"Content-Type": "application/xml", "Depth": "0"})
        if status != 207:
            raise SystemExit(f"PROPFIND {self.path}: HTTP {status}: {body!r}")
        return account.address.split("@")[0] in body.decode()


class Imap(Way):
    label = "IMAP SETACL"
    mailbox = "imap-shared"

    def __init__(self, owner: Account):
        self.imap = imaplib.IMAP4_SSL(common.HOST, common.IMAPS_PORT, ssl_context=common.TLS)
        self.imap.login(owner.address, owner.password)
        self.imap.create(self.mailbox)

    def answer(self, status: str, data: list) -> str:
        return "ok" if status == "OK" else f"{status} {data}"

    def share(self, account: Account, more: bool = False) -> str:
        return self.answer(*self.imap.setacl(self.mailbox, account.address, "lri" if more else "lr"))

    def unshare(self, account: Account) -> str:
        return self.answer(*self.imap.deleteacl(self.mailbox, account.address))

    def names(self, account: Account) -> bool:
        return account.address in str(self.imap.getacl(self.mailbox))


def ews_answer(status: int, body: str) -> str:
    codes = re.findall(r"<(?:\w+:)?ResponseCode[^>]*>(\w+)<", body)
    if status == 200 and codes and set(codes) == {"NoError"}:
        return "ok"
    return f"HTTP {status}: {codes} {re.findall(r'MessageText[^>]*>([^<]*)<', body)}"


def ews_user(account: Account) -> str:
    return (f"<t:UserId><t:PrimarySmtpAddress>{escape(account.address)}"
            "</t:PrimarySmtpAddress></t:UserId>")


class EwsPermissions(Way):
    """The permission set of a default folder, which is always sent whole."""

    def __init__(self, owner: Account, folder: str, element: str, permission: str):
        self.owner, self.folder, self.element = owner, folder, element
        self.permission = permission
        self.label = f"EWS UpdateFolder permissions on {folder}"
        self.shares: dict[str, str] = {}

    def permissions(self, shares: dict[str, str]) -> str:
        name, level = self.permission, self.permission + "Level"
        entries = "".join(f"<t:{name}>{user}<t:{level}>{value}</t:{level}></t:{name}>"
                          for user, value in shares.items())
        return f"<t:PermissionSet><t:{name}s>{entries}</t:{name}s></t:PermissionSet>"

    def update(self, shares: dict[str, str]) -> str:
        got = ews_answer(*ews(
            (self.owner.address, self.owner.password),
            "<m:UpdateFolder><m:FolderChanges><t:FolderChange>"
            f'<t:DistinguishedFolderId Id="{self.folder}"/><t:Updates><t:SetFolderField>'
            '<t:FieldURI FieldURI="folder:PermissionSet"/>'
            f"<t:{self.element}>{self.permissions(shares)}</t:{self.element}></t:SetFolderField>"
            "</t:Updates></t:FolderChange></m:FolderChanges></m:UpdateFolder>"))
        if got == "ok":
            self.shares = shares
        return got

    def share(self, account: Account, more: bool = False) -> str:
        return self.update({**self.shares, ews_user(account): "Editor" if more else "Reviewer"})

    def unshare(self, account: Account) -> str:
        return self.update({user: level for user, level in self.shares.items()
                            if user != ews_user(account)})

    def names(self, account: Account) -> bool:
        status, body = ews(
            (self.owner.address, self.owner.password),
            "<m:GetFolder><m:FolderShape><t:BaseShape>IdOnly</t:BaseShape><t:AdditionalProperties>"
            '<t:FieldURI FieldURI="folder:PermissionSet"/></t:AdditionalProperties></m:FolderShape>'
            f'<m:FolderIds><t:DistinguishedFolderId Id="{self.folder}"/></m:FolderIds>'
            "</m:GetFolder>")
        if ews_answer(status, body) != "ok":
            raise SystemExit(f"GetFolder: HTTP {status}: {body[:500]}")
        return account.address in body


class EwsCreate(EwsPermissions):
    """Shares a new folder each time, so it has no share to change or remove."""

    def __init__(self, owner: Account):
        super().__init__(owner, "msgfolderroot", "Folder", "Permission")
        self.label = "EWS CreateFolder with permissions"
        self.created = 0

    def share(self, account: Account, more: bool = False) -> str:
        return ews_answer(*ews(
            (self.owner.address, self.owner.password),
            '<m:CreateFolder><m:ParentFolderId><t:DistinguishedFolderId Id="msgfolderroot"/>'
            "</m:ParentFolderId><m:Folders><t:Folder>"
            f"<t:DisplayName>{self.name(account)}</t:DisplayName>"
            f"{self.permissions({ews_user(account): 'Reviewer'})}"
            "</t:Folder></m:Folders></m:CreateFolder>"))

    def name(self, account: Account) -> str:
        return "ews-" + account.address.split("@")[0]

    def names(self, account: Account) -> bool:
        """Whether the folder exists: a refused one must not be created unshared."""
        mailboxes = common.jmap("Mailbox/get", {"accountId": self.owner.id, "properties": ["name"]},
                                auth=self.owner.auth, using=USING)["list"]
        return self.name(account) in [mailbox["name"] for mailbox in mailboxes]


class EwsDelegate(Way):
    label = "EWS delegates"

    def __init__(self, owner: Account):
        self.owner = owner

    def call(self, operation: str, inner: str, attributes: str = "") -> tuple[int, str]:
        return ews((self.owner.address, self.owner.password),
                   f"<m:{operation}{attributes}><m:Mailbox><t:EmailAddress>"
                   f"{escape(self.owner.address)}</t:EmailAddress></m:Mailbox>{inner}"
                   f"</m:{operation}>")

    def share(self, account: Account, more: bool = False) -> str:
        level = "Editor" if more else "Reviewer"
        return ews_answer(*self.call(
            "UpdateDelegate" if more else "AddDelegate",
            f"<m:DelegateUsers><t:DelegateUser>{ews_user(account)}<t:DelegatePermissions>"
            f"<t:ContactsFolderPermissionLevel>{level}</t:ContactsFolderPermissionLevel>"
            "</t:DelegatePermissions></t:DelegateUser></m:DelegateUsers>"))

    def unshare(self, account: Account) -> str:
        return ews_answer(*self.call(
            "RemoveDelegate", f"<m:UserIds>{ews_user(account)}</m:UserIds>"))

    def names(self, account: Account) -> bool:
        status, body = self.call("GetDelegate", "", ' IncludePermissions="true"')
        if status != 200:
            raise SystemExit(f"GetDelegate: HTTP {status}: {body[:500]}")
        return account.address in body


def main() -> None:
    common.update_singleton("Exchange", {"enable": True})
    common.reload_settings()
    owner = new_account(HOME, "owner", SECOND)
    # A second owner, since EWS delegates are shares of the default folders as well.
    delegator = new_account(HOME, "delegator", SECOND)
    inside = new_account(HOME, "inside")
    accepted = {"an account in the owner's domain": inside,
                "an account with an alias in it": new_account(AWAY, "aliased", HOME),
                "an account in the domain of the owner's alias": new_account(SECOND, "second")}
    outside = new_account(AWAY, "outside")
    moved = new_account(AWAY, "moved", HOME)
    missing = new_account(AWAY, "missing")
    admin_account_set(destroy=[missing.id])

    ways: list[Way] = [way(owner, kind) for kind in JMAP_TYPES for way in (Jmap, JmapWhole)]
    ways += [Dav(owner, root) for root in ("cal", "card", "file")]
    ways += [Imap(owner), EwsPermissions(owner, "inbox", "Folder", "Permission"),
             EwsPermissions(owner, "calendar", "CalendarFolder", "CalendarPermission"),
             EwsDelegate(delegator)]
    creates: list[Way] = [JmapCreate(owner, kind) for kind in JMAP_TYPES] + [EwsCreate(owner)]

    def refused(way: Way, operation: str, **args) -> None:
        """operation must answer for outside what it answers for missing."""
        got, want = (account.hide(getattr(way, operation)(account, **args))
                     for account in (outside, missing))
        check(got == want != "ok",
              f"{way.label}: {operation} {args or ''} of an account in another domain: {got}, "
              f"missing account: {want}")

    for way in ways + creates:
        for label, account in accepted.items():
            got = way.share(account)
            check(got == "ok" and way.names(account), f"{way.label}: {label} is accepted: {got}")
        refused(way, "share")
        check(not way.names(outside), f"{way.label}: the refused account is not named")
    for way in ways:
        if isinstance(way, (Imap, EwsDelegate)):
            refused(way, "unshare")
        if isinstance(way, EwsDelegate):
            refused(way, "share", more=True)
        got = way.share(moved)
        check(got == "ok", f"{way.label}: an account about to leave the domain is accepted: {got}")
        way.unshare(inside)

    admin_account_set(update={moved.id: {"aliases": {}}})
    for way in ways:
        check(way.names(moved), f"{way.label}: the share stays after the account left the domain")
        got = way.share(moved, more=True)
        check(got == "ok", f"{way.label}: the share with that account can be changed: {got}")
        got = way.share(inside)
        check(got == "ok" and way.names(moved),
              f"{way.label}: another share can be added next to it: {got}")
        got = way.unshare(moved)
        check(got == "ok" and not way.names(moved),
              f"{way.label}: the share with that account can be removed: {got}")
        got = moved.hide(way.share(moved))
        want = missing.hide(way.share(missing))
        check(got == want != "ok", f"{way.label}: the removed share cannot be added again: {got}")

    # An id in a principal URL is only resolved for accounts the login may look up.
    way = Dav(owner, "cal", by_id=True)
    refused(way, "share")
    common.update_singleton("Sharing", {"allowDirectoryQueries": True})
    common.reload_settings()
    got = way.share(inside)
    check(got == "ok" and way.names(inside),
          f"{way.label}, allowDirectoryQueries on: an account in the owner's domain: {got}")
    refused(way, "share")
    common.update_singleton("Sharing", {"allowDirectoryQueries": False})
    common.update_singleton("Exchange", {"enable": False})
    common.reload_settings()
    common.finish()


if __name__ == "__main__":
    main()
