#!/usr/bin/env python3
"""An app password or API key cannot manage its own account's credentials.

A session signed in with either one may not create credentials for its own
account, change the expiry, allowed IPs or permissions of that account's
credentials, or change them through x:Account/set. It may rename and revoke
them. Checks that a session signed in with the password may do all of it, and
that an administrator's API key manages the credentials of another account.
"""

from __future__ import annotations

import secrets

import common
from common import check

DOMAIN = "example.org"
LIMITS = {"allowedIps": {"127.0.0.0/8": True, "::1": True}, "expiresAt": "2099-01-01T00:00:00Z"}
KINDS = ("AppPassword", "ApiKey")
NARROWED = {"permissions": {"@type": "Disable", "permissions": {"imapAclSet": True}}}


def outcome(kind: str, auth: str, account: str, **args) -> tuple[str, dict]:
    """The error type of a /set call for one object, or "ok", and the full response."""
    result = common.jmap(f"x:{kind}/set", {"accountId": account, **args}, auth=auth)
    for field in ("notCreated", "notUpdated", "notDestroyed"):
        for error in (result.get(field) or {}).values():
            return error["type"], result
    return "ok", result


def expect(want: str, label: str, kind: str, auth: str, account: str, **args) -> dict:
    got, result = outcome(kind, auth, account, **args)
    check(got == want, f"{label}: {got}, want {want}")
    return result


def limits(kind: str, auth: str, account: str, credential: str) -> dict:
    found = common.jmap(f"x:{kind}/get", {"accountId": account, "ids": [credential]},
                        auth=auth)["list"][0]
    return {name: found[name] for name in ("allowedIps", "expiresAt", "permissions")}


def main() -> None:
    address, password = common.new_account(DOMAIN, "limits")
    owner = f"{address}:{password}"
    user = common.account_id(owner)

    for kind in KINDS:
        made = common.create(kind, {"description": "device", **LIMITS}, auth=owner)
        session = (f"{address}:{made['secret']}" if kind == "AppPassword"
                   else f"Bearer {made['secret']}")
        before = limits(kind, owner, user, made["id"])
        for other in KINDS:
            expect("forbidden", f"{kind} creates an {other} for its account", other, session, user,
                   create={"new": {"description": "second"}})
        for patch in ({"allowedIps": {}}, {"expiresAt": None},
                      {"expiresAt": "2099-12-31T00:00:00Z"}, NARROWED):
            expect("forbidden", f"{kind} sets its own {next(iter(patch))}", kind, session, user,
                   update={made["id"]: patch})
        check(limits(kind, owner, user, made["id"]) == before, f"{kind} keeps its limits")
        expect("ok", f"{kind} changes its description", kind, session, user,
               update={made["id"]: {"description": "renamed"}})
        expect("ok", f"the password changes the limits of the {kind}", kind, owner, user,
               update={made["id"]: {"allowedIps": {}, "expiresAt": None, **NARROWED}})
        expect("ok", f"{kind} revokes itself", kind, session, user, destroy=[made["id"]])

    # An administrator with a password, an app password and an API key.
    name, admin_password = f"admin-{secrets.token_hex(4)}", secrets.token_urlsafe(18)
    admin = common.create("Account", {
        "@type": "User", "name": name, "domainId": common.domain_id(DOMAIN),
        "roles": {"@type": "Admin"},
        "credentials": {"0": {"@type": "Password", "secret": admin_password}},
    })["id"]
    login = f"{name}@{DOMAIN}"
    key = "Bearer " + common.create("ApiKey", {"description": "panel"},
                                    auth=f"{login}:{admin_password}")["secret"]
    app_password = common.create("AppPassword", {"description": "phone"},
                                 auth=f"{login}:{admin_password}")["secret"]

    for kind in KINDS:
        result = expect("ok", f"admin API key creates an {kind} for another account", kind, key,
                        user, create={"new": {"description": "issued", **LIMITS}})
        issued = (result.get("created") or {}).get("new", {}).get("id")
        if issued:
            expect("ok", f"admin API key changes the limits of another account's {kind}", kind,
                   key, user, update={issued: {"allowedIps": {}, "expiresAt": None, **NARROWED}})
            expect("ok", f"admin API key revokes another account's {kind}", kind, key, user,
                   destroy=[issued])
        expect("forbidden", f"admin API key creates an {kind} for its own account", kind, key,
               admin, create={"new": {"description": "second"}})

    def reset(password: str) -> dict:
        return {"credentials/0/secret": password}

    for label, session in (("API key", key), ("app password", f"{login}:{app_password}")):
        expect("forbidden", f"admin {label} sets its own account's password", "Account", session,
               admin, update={admin: reset(secrets.token_urlsafe(18))})
        expect("ok", f"admin {label} changes its own account's description", "Account", session,
               admin, update={admin: {"description": f"changed by {label}"}})
    status, _ = common.http("GET", "/jmap/session", auth=f"{login}:{admin_password}")
    check(status == 200, f"the administrator's password still signs in (HTTP {status})")

    changed = secrets.token_urlsafe(18)
    expect("ok", "admin API key sets another account's password", "Account", key, admin,
           update={user: reset(changed)})
    status, _ = common.http("GET", "/jmap/session", auth=f"{address}:{changed}")
    check(status == 200, f"the new password signs in (HTTP {status})")
    expect("ok", "admin password sets its own account's password", "Account",
           f"{login}:{admin_password}", admin, update={admin: reset(secrets.token_urlsafe(18))})
    common.finish()


if __name__ == "__main__":
    main()
