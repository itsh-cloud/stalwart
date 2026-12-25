#!/usr/bin/env python3
"""Exchange is off by default, and when on it is held to the same limits as JMAP.

Run it in the server's network namespace, as rcpt_fail_limit.py is, since it
counts failed recipients the same way. It checks, in order:

1. With the default settings neither EWS nor MAPI is served. Setting
   `x:Exchange.enable` and reloading serves both, so the 404 comes from the
   switch.
2. With `allowDirectoryQueries` off, EWS `ResolveNames` and a directory
   `FindPeople` run by one account return nothing for a second account's name
   or address. With it on they find that account, so the queries can match.
3. Failed recipients of EWS submissions (`CreateItem` with
   `MessageDisposition="SendOnly"`) count against the login, which is then
   refused over EWS and SMTP alike, and no IP is banned.
4. An EWS submission to a valid and some unknown recipients is sent to the
   valid one, and its failures count as well.

Checks 1 and 2 cover upstream behaviour and pass on stock 1.3.2 as well;
checks 3 and 4 fail there.
"""

from __future__ import annotations

import re
from xml.sax.saxutils import escape

import common
import rcpt_fail_limit as rcpt
from common import check

DOMAIN = rcpt.DOMAIN
RATE = rcpt.RATE

EWS_PATH = "/EWS/Exchange.asmx"
EXCHANGE_PATHS = (EWS_PATH, "/mapi/emsmdb")

SOAP = """<?xml version="1.0" encoding="utf-8"?>
<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"
    xmlns:t="http://schemas.microsoft.com/exchange/services/2006/types"
    xmlns:m="http://schemas.microsoft.com/exchange/services/2006/messages">
  <soap:Header><t:RequestServerVersion Version="Exchange2016"/></soap:Header>
  <soap:Body>{}</soap:Body>
</soap:Envelope>"""

# Element text in a response, as (local name, text).
TEXT_RE = re.compile(r"<(?:[\w-]+:)?([\w-]+)(?:\s[^>]*)?>([^<]+)</")


def ews(login: tuple[str, str], body: str) -> tuple[int, str]:
    status, out = common.http("POST", EWS_PATH, SOAP.format(body).encode(),
                              auth=":".join(login),
                              headers={"Content-Type": "text/xml; charset=utf-8"})
    return status, out.decode(errors="replace")


def response_classes(body: str) -> list[str]:
    return re.findall(r'ResponseClass="(\w+)"', body)


def texts(body: str) -> list[str]:
    """Element texts of a response, leaving out MessageText, which can quote
    the query."""
    return [text.strip().lower() for name, text in TEXT_RE.findall(body)
            if name != "MessageText"]


def resolve_names(login: tuple[str, str], entry: str) -> tuple[int, str]:
    return ews(login, '<m:ResolveNames ReturnFullContactData="true" '
                      'SearchScope="ActiveDirectory">'
                      f"<m:UnresolvedEntry>{escape(entry)}</m:UnresolvedEntry>"
                      "</m:ResolveNames>")


def find_people(login: tuple[str, str], query: str) -> tuple[int, str]:
    return ews(login, "<m:FindPeople>"
                      '<m:IndexedPageItemView BasePoint="Beginning" '
                      'MaxEntriesReturned="100" Offset="0"/>'
                      "<m:ParentFolderId>"
                      '<t:DistinguishedFolderId Id="directory"/>'
                      "</m:ParentFolderId>"
                      f"<m:QueryString>{escape(query)}</m:QueryString>"
                      "</m:FindPeople>")


def send(login: tuple[str, str], recipients: list[str]) -> tuple[int, str]:
    mailboxes = "".join(f"<t:Mailbox><t:EmailAddress>{escape(address)}</t:EmailAddress>"
                        "</t:Mailbox>" for address in recipients)
    return ews(login, '<m:CreateItem MessageDisposition="SendOnly">'
                      "<m:Items><t:Message>"
                      "<t:Subject>acceptance</t:Subject>"
                      '<t:Body BodyType="Text">acceptance</t:Body>'
                      f"<t:ToRecipients>{mailboxes}</t:ToRecipients>"
                      "</t:Message></m:Items>"
                      "</m:CreateItem>")


def set_directory_queries(allowed: bool) -> None:
    common.update_singleton("Sharing", {"allowDirectoryQueries": allowed})
    common.reload_settings()


def directory_finds(login: tuple[str, str], other: str) -> dict[str, bool]:
    """Whether each lookup by login returns anything naming the account other."""
    name = other.split("@")[0]
    found = {}
    for label, (status, body) in (
        ("ResolveNames by address", resolve_names(login, other)),
        ("ResolveNames by name", resolve_names(login, name)),
        ("FindPeople by name", find_people(login, name)),
    ):
        if status != 200:
            raise SystemExit(f"{label}: HTTP {status}: {body[:500]}")
        found[label] = any(name in text for text in texts(body))
    return found


def main() -> None:
    # 1. The switch.
    for path in EXCHANGE_PATHS:
        status, _ = common.http("POST", path, b"")
        check(status == 404, f"default settings: POST {path} is not served: {status}, want 404")
    common.update_singleton("Exchange", {"enable": True})
    common.reload_settings()
    for path in EXCHANGE_PATHS:
        status, _ = common.http("POST", path, b"")
        check(status in (200, 401), f"enabled: POST {path} answers: {status}, want 200 or 401")

    first, first_pw = common.new_account(DOMAIN, "ews-a")
    second, _ = common.new_account(DOMAIN, "ews-b")
    login = (first, first_pw)

    # 2. The directory gate.
    set_directory_queries(False)
    for label, found in directory_finds(login, second).items():
        check(not found, f"allowDirectoryQueries off: {label} finds nothing of another account")
    set_directory_queries(True)
    for label, found in directory_finds(login, second).items():
        check(found, f"allowDirectoryQueries on: {label} finds the other account")
    set_directory_queries(False)

    # 3. EWS submissions count against the login.
    common.update_singleton("Security", {"abuseBanRate": {"count": RATE, "period": 3600000}})
    common.update_singleton("MtaStageRcpt", {"waitOnFail": {"else": "1s"},
                                             "maxFailures": {"else": "20"}})
    common.reload_settings()
    rcpt.unblock_all()
    sender = common.new_account(DOMAIN, "ews-c")
    status, body = send(sender, [first])
    check(response_classes(body) == ["Success"],
          f"EWS submission to a valid recipient: HTTP {status}, {response_classes(body)}")
    status, body = send(sender, rcpt.missing(RATE + 1))
    check(response_classes(body) == ["Error"],
          f"EWS submission to unknown recipients fails: HTTP {status}, {response_classes(body)}")
    status, body = send(sender, [first])
    message = re.search(r"MessageText>([^<]*)<", body)
    check(response_classes(body) == ["Error"],
          f"EWS submission to a valid recipient after the limit: {response_classes(body)}, "
          f"want Error ({message.group(1) if message else 'no message'})")
    codes = rcpt.rcpt_codes([first], sender)
    check(codes == [451], f"same login over SMTP after the EWS failures: {codes}, want [451]")
    check(not rcpt.blocked_ips(), "no IP is banned for the EWS failures")
    check(rcpt.greets(), "the client IP still gets a greeting")

    # 4. A submission that is sent despite unknown recipients counts them.
    partial = common.new_account(DOMAIN, "ews-d")
    status, body = send(partial, [first] + rcpt.missing(RATE))
    check(response_classes(body) == ["Success"],
          f"EWS submission to a valid and {RATE} unknown recipients: "
          f"HTTP {status}, {response_classes(body)}, want Success")
    status, body = send(partial, [first] + rcpt.missing(1))
    check(response_classes(body) == ["Error"],
          f"the next one goes over the limit and is refused: {response_classes(body)}, want Error")
    codes = rcpt.rcpt_codes([first], partial)
    check(codes == [451], f"same login over SMTP after the partial submissions: {codes}, want [451]")

    rcpt.unblock_all()
    common.finish()


if __name__ == "__main__":
    main()
