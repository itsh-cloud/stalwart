# ITSH fork of Stalwart

This fork tracks upstream [stalwartlabs/stalwart](https://github.com/stalwartlabs/stalwart)
and carries nine behavioural patches plus build changes. Everything else is
upstream.

Base: **v1.4.0**. Branch: **`itsh/v1.4.0`**.

Previous bases: v1.3.2 on `itsh/v1.3.2`, v1.2.1 on `itsh/v1.2.1`, v1.1.1 on
`itsh/v1.1.1`, v0.16.27 on `itsh/v0.16.27`, v0.16.26 on `itsh/v0.16.26`,
v0.16.25 on `itsh/v0.16.25`, v0.16.19 on `itsh/v0.16.19` and v0.15.5 on
`itsh/v0.15.5`, kept for the rollback images.

1.0.0 changed the database layout, so a 0.16 store does not open on this build.
Upstream's `stalwart-migrate` copies a 0.16.27 store into a new one. Use its
`-oss` build, since this image is built without `enterprise`.

## The authenticated recipient failure patch

`crates/smtp/src/inbound/rcpt.rs` limits failed recipients of an authenticated
session per login instead of counting them towards the IP ban.

Upstream counts every failed `RCPT TO` against the remote IP under the abuse
ban rate and blocks the IP once it is exceeded, authenticated or not. When many
authenticated clients share one egress IP, behind NAT or a cluster's nodes, one
client sending to non-existent local recipients gets the shared IP banned and
cuts off every other client behind it.

An authenticated session now counts its failures against its login
(`Server::is_rcpt_fail_limited` in `crates/common/src/network/security.rs`): the
abuse ban rate's count, over a window of one hour instead of that rate's period
(a day by default). A login over that rate is refused with `451 4.3.0` and disconnected,
and every later `RCPT TO` from that login is refused the same way before any
lookup until the window ends. No IP is blocked on this path.

A user's JMAP and Exchange submissions run as local SMTP sessions and count
against the same login. Each session carries its origin (`SessionOrigin` in
`crates/smtp/src/inbound/login_limit.rs`, which holds the fork's session-side
code): a network client, a user's JMAP or Exchange submission, or a message the
server sends on its own, such as an iMIP reply or an alarm, which never counts.

The counter is keyed by a hash of the login under its own prefix,
`KV_RATE_LIMIT_RCPT_AUTH` (200), so nothing counted against an IP reaches a
login's count.

Upstream's `is_rate_allowed` has no read-only mode at 1.x, so the check before
the lookup increments the counter by zero instead.

### Scope and cost

- Unauthenticated sessions keep the IP ban unchanged.
- Network clients from an allowlisted IP are exempt, as they are from the IP
  ban. JMAP and Exchange submissions connect from loopback, which is always
  allowlisted, so for them the origin decides, not the IP.
- The limit belongs to the account: signing in by an alias or in another case
  counts against the same login.
- The per-session `maxFailures` limit (`MtaStageRcpt`) applies to both paths
  unchanged.
- Resetting the rate limiters
  (`crates/services/src/task_manager/tasks/maintenance.rs`) clears the per-login
  counters too.

### Residual behaviour

There is no IP-level backstop on this path. An attacker holding K logins behind
one IP gets K times the rate in failed lookups per window.

The one-hour window is a trade. Whoever can make the login fail recipients can
stop it from sending for up to an hour. That is anyone who signs in with its
password or one of its app passwords, and anyone who can make a client of that
login send to unknown addresses, such as a website's contact form that sends
through the mailbox. In return a login can probe more addresses per day than
the abuse ban rate allows an IP: with the default one-day period, 24 windows of
the same count.

A JMAP or Exchange submission made as a group account, which any member may
do, counts against the group, not the member. So any member can hold the
group's sending for up to an hour, and each group gives a member one more
budget to probe with. An Exchange submission counts against the account it is
sent from, for which `queue()` in `crates/exchange/src/submit.rs` builds the
session. `submit()` allows the login's own account, a group it is a member of,
or, with the `impersonate` permission, any account.

Since 1.3.2 an Exchange submission with some unknown recipients is sent to the
others, and the sender gets a non-delivery report. Its failures count all the
same, and a refusal at the limit is temporary, so that submission is refused as
a whole.

EWS `GetMailTips`, since 1.3.2, tells a login whether a local address exists
without a `RCPT TO`, up to 50 addresses per request, so with Exchange on these
lookups are not counted.

Both checks fail open on a rate-store error, as upstream's IP check does.

### Accepting the change

Unit tests next to the counter cover the limit, a login reconnecting over it,
a second login, a check that does not count, counts under the IP counters'
prefix, the reset by prefix and the one-hour window; those next to
`SessionOrigin` cover which sessions count:

```sh
cargo test -p common --lib network::security::rcpt_auth_tests
cargo test -p smtp --lib inbound::login_limit
```

`tests/itsh/rcpt_fail_limit.py` checks the session end to end: the
unauthenticated ban, the authenticated refusal without a ban, the refusal of a
reconnecting login, an unaffected second login on the same IP, an allowlisted
IP whose failures do not count afterwards, an account signing in by its alias
and in upper case, and failed JMAP submissions refusing the login over JMAP and
SMTP. It fails on stock 1.4.0, where the first authenticated login over the
rate gets the shared IP banned. `tests/itsh/exchange.py` checks that failed
EWS submissions refuse the login over EWS and SMTP without banning the IP, and
that a submission sent despite unknown recipients counts them, which fails on
stock 1.4.0 too.

## The read receipt hook patch

`MdnSender::send` (`crates/smtp/src/reporting/mdn.rs`), which sends the read
receipts of JMAP `MDN/send` and of Exchange (EWS, ActiveSync and MAPI), runs the
DATA-stage MTA hooks before it queues a receipt.

Upstream queues read receipts without a DATA stage, so no MTA hook sees them,
while the messages a user submits pass the hooks. A deployment that
enforces sending limits or records sent mail in a hook misses every read
receipt.

The hooks see the session's envelope, with the sending account's login, its
address as the sender (the JMAP identity's or the Exchange account's) and the
receipt's recipients, and the generated receipt as the message (`run_mdn_hooks`
in `crates/smtp/src/reporting/mdn_hooks.rs`). Their verdict applies as on the
SMTP path. A reject, or a hook error with `tempFailOnError` on, leaves the
receipt unqueued, and `MDN/send` reports it in `notSent`. A discard reports it
as sent without queueing it. Changes to the headers, body and recipients apply,
and a change of sender replaces the receipt's null return path.

### Residual behaviour

Milters and the spam filter still do not run for read receipts, as upstream.
A hook sees the account's address as the sender, while the receipt is queued
with a null return path. It also sees the recipients before aliases and
mailing lists are resolved, which the SMTP path does at RCPT. `MDN/send`
reports a rejected receipt as not queued, without the hook's reply text. An
Exchange client is not told of a rejected receipt, which is only logged.

The notices of booking pages and meeting polls, new in 1.3.0, run no hooks. The
server queues them itself (`send_notice` in `crates/scheduling/src/mail.rs`)
without a session, from an address at the owner's domain, to visitors and to any
address a poll invites. Both features are on by default. In the calendar
scheduling settings, `pollEnable` stops new polls, while `bookingEnable` only
stops visitors from booking: a booking the owner creates still sends its
notices. Who can cause them is decided by the permissions `sysBookingCreate` and
`sysPollCreate`, which roles created before 1.3.0 lack until the server runs once
with `STALWART_UPDATE_ROLE_PERMISSIONS`. `pollMaxInvitationsPerDay` (100) caps an
account's poll invitations.

### Accepting the change

`tests/itsh/mdn_hooks.py` registers a hook and sends read receipts with
`MDN/send`. An accepting hook must see the receipt with the sending account's
login and the receipt's recipient, and the receipt must be delivered. A
rejecting hook must stop the receipt, and `MDN/send` must report it in
`notSent`. A discard, an added header and a change of sender must apply, the
last to its own receipt only. The hook must also see and be able to stop the
receipt EWS sends when a message is marked as read. It fails on stock 1.4.0,
where the hook sees no receipt.

## The mailbox sharing patch

`Mailbox/set` (`crates/jmap/src/mailbox/set/`) refuses permissions on a new
mailbox in another account unless the creator has the share right on its parent.

Without the share right a new mailbox is created without permissions, as IMAP
`CREATE` does. A parent created in the same request counts as one without the
share right, so sharing nested new mailboxes takes separate requests. The owner,
members of a group account and holders of `impersonate` are not affected.

### Accepting the change

`tests/itsh/mailbox_sharing.py` checks the refusal, also below a parent created
in the same request, and that a child without permissions, a sharee with the
share right and the owner still work.

## The mailbox role patch

Giving a mailbox in another account a role needs the share right: on the mailbox
itself for a `Mailbox/set` update (`crates/jmap/src/mailbox/set/`) and for
IMAP `SETMETADATA` of `/private/specialuse`
(`crates/imap/src/op/metadata/set.rs`), on the parent for a `Mailbox/set` create
and for IMAP `CREATE` with `USE` (`crates/imap/src/op/create.rs`). The other
rights each operation needs still apply.

A `Mailbox/set` update that repeats the current role is not a change and passes.

### Accepting the change

`tests/itsh/mailbox_role.py` checks the refusals over JMAP and IMAP, that
renaming and creating without a role still work, and that the owner and a sharee
with the share right may set a role.

## The sharing domain patch

A mailbox, calendar, address book or file folder can only be newly shared with
an account that has an address in one of its owner's domains.

Upstream limits shares to the tenant of the owner, which is `enterprise` code.
This build has no tenants and limits them to the owner's domains instead.

`Grantees` (`crates/common/src/sharing/grantee.rs`) finds the accounts an owner
may share with: those whose primary address or an enabled alias is in the same
domain as one of the owner's. An account outside these domains is answered like
one that does not exist. The rule covers:

- JMAP `shareWith` of `Mailbox`, `Calendar`, `AddressBook` and `FileNode`, on
  create and update (`acl_validate` in `crates/jmap/src/api/acl.rs`).
- DAV `ACL` (`crates/dav/src/common/acl/aces.rs`).
- IMAP `SETACL` and `DELETEACL` (`crates/imap/src/op/acl.rs`). Removing rights
  the account does not have is refused too, since it is refused for an unknown
  account.
- Exchange folder permissions over EWS and MAPI
  (`crates/exchange/src/folders/write/acl.rs`) and EWS delegates
  (`crates/exchange/src/ews/delegate.rs`). EWS checks the accounts of a request
  before it creates or renames the folder, as it does for unknown addresses.

### Scope and cost

- The owner of the item counts, not the login that shares it, so a sharee with
  the share right and a login with `impersonate` follow the owner's domains.
- A group is a grantee by its own addresses, not by those of its members.
- Existing shares stay and can be changed and removed, also when the grantee has
  no address in the owner's domains, or no longer has one.
- The delegates of a resource account (`delegateIds` of `x:Account/set`) are set
  by an administrator and may be in any domain.
- Shares are checked when they are added. The check costs one cached account
  lookup for the owner, and the lookup of each new grantee that upstream already
  makes. EWS folder permissions and delegates look a new grantee up twice. A
  refused id is also read from the store, as a missing one is.

### Residual behaviour

An owner with several domains can share between two accounts only if one of them
has an alias in the other's domain. Where unrelated accounts have addresses in
the same domain, they can share with each other.

A mail folder created over Exchange below a shared one takes over the shares of
its parent, those with other domains included, as on upstream.

A delegate rule written over MAPI can forward meeting messages to an account in
any domain, as a Sieve redirect can. It shares no folder.

### Accepting the change

A unit test next to the rule covers which addresses match:

```sh
cargo test -p common --lib sharing::grantee
```

`tests/itsh/sharing_domains.py` checks each way to share except MAPI: an account
in the owner's domain and one with an alias there are accepted, an account in
another domain gets the answer of a missing one, and a share whose grantee has
left the domain can still be changed and removed. It fails on stock 1.4.0, which
accepts the account in the other domain.

## The credential limits patch

A session signed in with an app password or API key cannot manage the
credentials of its own account:

- `x:AppPassword/set` and `x:ApiKey/set`
  (`crates/jmap/src/registry/mapping/account/secondary.rs`) refuse to create
  one, and to change `expiresAt`, `allowedIps` or `permissions` of one, in
  either direction.
- `x:Account/set` (`crates/jmap/src/registry/mapping/principal/mod.rs`) refuses
  any change to them.

Changing a description and revoking a credential stay allowed. A session signed
in with a password, a passkey or OAuth is not affected.

### Accepting the change

`tests/itsh/credential_limits.py` checks each refusal for an app password and
an API key, that the password still may, and that an administrator's API key
creates, changes and revokes both kinds for another account and sets its
password.

## The sign-in patch

A sign-in and the access data it gets belong to the same version of the
credential.

Each entry of the access token cache keeps a version of the account password and
of every app password and API key, a 64-bit hash of the stored secret, and a
hash of the account settings it was built from. A sign-in reads the account from
the store, and `Server::signed_in_access_token`
(`crates/common/src/auth/access_token.rs`) compares its hash with the entry's:

- If the hashes match, the entry is used. This is the usual case and costs one
  cache lookup and the hash.
- Otherwise the account is read again. If the entry matches the stored account,
  it is used. If not, it is dropped and built again from the store, at most once
  per sign-in and once for all sign-ins that wait for it.

`Server::verified_access_token` does the same after a password, app password or
API key was verified, and refuses the sign-in unless the entry holds the
verified version. Sign-ins through an external directory have no stored secret
to compare and use the first function.

`AccessToken::renew_session`, which continues a session on the current account,
compares the version of its app password or API key too. The cache builds its
entries only from accounts and settings it reads itself.

No script in `tests/itsh/` covers this patch.

## The request login patch

JMAP, DAV and Exchange requests check their login again once their body is read,
and JMAP requests also before each method call.

`Server::recheck_access_token` (`crates/common/src/auth/oauth/grant.rs`) uses
the check that IMAP, POP3, ManageSieve and SMTP sessions, event sources and
WebSocket connections use while they last. A token is current while it is built
from the account's entry in the access token cache, its credential has not
expired and, for an OAuth token, no grant was revoked since it was read.
Otherwise the token is built again from the current account: with the same
password, app password or API key, the same OAuth grant and the current
permissions. That fails when the password, app password or API key was changed or
removed, has expired or does not allow the client's IP, the OAuth grant was
revoked, or the account was deleted or may no longer sign in. An expired account
password leaves only the rights needed to change it, and ends an OAuth token
whose scopes do not allow that.

The checks are:

- `POST /jmap`, `POST /jmap/upload`, DAV, EWS, ActiveSync commands and device
  management, MAPI and Autodiscover, once the body is read. The request is then
  refused as a whole, with 401 or 403.
- `handle_jmap_request` (`crates/jmap/src/api/request.rs`), before each method
  call, also over WebSocket. A call whose login ended is refused with the method
  error `forbidden`, as are the calls after it. Calls that ran keep their
  results.
- `x:AccountSettings/set`, `x:AccountPassword/set`, `x:AppPassword/set`,
  `x:ApiKey/set` and `x:Passkey/set` (`account` in
  `crates/jmap/src/registry/mapping/account/mod.rs`) on the login's own account,
  against the account they read. The write asserts that revision.
- ActiveSync `Sync` and `Ping`, when a change ends their wait. As in an IMAP
  `IDLE`, changed permissions end the request. When the account's groups or
  shares changed, the client is told to sync its folders again.

### Scope and cost

- A check of a current token costs one cache lookup.
- A change of an account removes its cache entry at once on the node that makes
  it. Other nodes learn of it through the cluster coordinator, as they do for
  new requests.
- A JMAP request that changes the password of its own login has its later calls
  refused.

No script in `tests/itsh/` covers this patch.

## The WebUI from source

The image ships the WebUI at `/opt/stalwart/webui/`, built from the source of
[stalwartlabs/webui](https://github.com/stalwartlabs/webui) with its SEL-only
code removed, and the server serves it from that directory for an Application
whose `resourceUrl` is `file:///opt/stalwart/webui/`.

Upstream's default Application downloads the release bundle `webui.zip`, which
upstream builds from the whole source, SEL-only dashboard and live tracing
pages included. The loader takes only a zip and prefers the copy it cached in
the blob store over `resourceUrl` until `autoUpdateInterval` (90 days by
default) runs out, so a WebUI that changed in a new image would not be served
after a restart. A directory has no cached copy.

### The build

The `webui` stage of `Dockerfile.itsh` fetches the tag `v<WEBUI_VERSION>`,
fails unless it resolves to `WEBUI_COMMIT` and checks out that commit. It then
deletes the SEL-only paths `webui/sel-delete.txt` lists, failing if one is
missing, since upstream may have moved that code.
`.github/scripts/strip_webui_sel.py` removes the SEL-only snippets that
register or refer to them and fails unless the files and counts match
`webui/sel-snippets.txt`. A reference left behind does not resolve, so it fails
the build. Neither step edits through a patch, which would have to carry the
SEL-only text as removed lines; `webui/sel.patch` only adds the
`itsh-sel-free-bundle` plugin to `vite.config.ts`.

`.github/scripts/check_webui_sel.py` then runs on the result. A file naming
`LicenseRef-SEL` without the dual license fails it, as does any line of a
dual-licensed file that names `LicenseRef-SEL` outside the dual license
identifier; only `.git`, `node_modules`, `LICENSES` and the top-level README
are skipped. `npm ci` installs the locked dependencies without running install
scripts (only fsevents, which is macOS-only, has one) and refuses a package
whose `engines` exclude the Node version. The `node` image is the newest LTS
release; upstream builds its release with 22. `npm run build` type-checks and
bundles without network access, and the plugin fails the build if a bundled
module lies under a path the deletion list names, which it reads from
`SEL_DELETE_LIST`, or names `LicenseRef-SEL` without the dual license. The
build log records a sha256 over the files of `dist/`. The runtime image gets
`dist/` owned by root and read-only.

### The loader patch

`WebApplicationManager::unpack` in `crates/common/src/manager/application.rs`
first checks whether a `file://` `resourceUrl` names a directory below
`/opt/stalwart`, by plain path components only. Any other directory takes the
zip path and is never served from the directory. For one that does,
`walk_directory` checks the
manifest as in a zip before it reads anything else, then builds the routes an
unpacked bundle would get: the index gets each prefix's base href and the
Application's OAuth meta tags, and `oauth-client.json` becomes the client
template. Neither it nor `stalwart-app.json` is served as a file, and nothing
under a top-level `.vite/` is. The walk refuses symbolic links, special files,
any name that is not valid UTF-8 or not one plain path component, a file with
more than one hard link and anything group- or world-writable, so every file it
serves lies inside the directory. Nothing is read from or written to the bundle
cache, and there is no staging directory to delete when the routes are
replaced. Files are read from the directory per request, as they are from a
staging directory. Zip files and HTTP URLs take upstream's path unchanged.

A restart on a new image serves the new WebUI without a refresh, and
`autoUpdateInterval` and `unpackDirectory` do not apply. The server accepts
only a WebUI whose manifest major version is 2.

A store without any Application gets a default one that serves
`file:///opt/stalwart/webui/` instead of upstream's release bundle
(`crates/common/src/manager/defaults.rs`). An Application already stored keeps
its `resourceUrl`.

### Residual behaviour

Files are opened again on each request, so whoever can write into the
directory could replace an entry with a symbolic link after the walk. In the
image only root can write there.

The WebUI built here has no dashboard or live tracing pages.

### Accepting the change

Unit tests next to the walk cover a built WebUI and the `.vite/` it skips, the
base and plain-component rule, the manifest rules and that the manifest is
checked first, the OAuth client document, and the refusal of symbolic links (a
symlinked directory named with a trailing slash included), hard links and
writable entries:

```sh
cargo test -p common --lib manager::application::directory_tests
```

`tests/itsh/webui_dir.py` points an Application at the directory and checks
the rewritten index, every asset it loads and the files that must not be
served, then that an index changed in a second image is served after a restart
without a refresh. It fails on stock 1.4.0, which reads a `file://` URL as a
zip and serves nothing from a directory. `tests/itsh/plants/webui_sel.sh`
and `tests/itsh/plants/webui_strip.sh` check `check_webui_sel.py` and
`strip_webui_sel.py`.

### Bumping the WebUI

1. Set `WEBUI_VERSION` and `WEBUI_COMMIT` in `Dockerfile.itsh` to the new tag
   and the commit it resolves to:
   `git ls-remote https://github.com/stalwartlabs/webui.git 'refs/tags/vX.Y.Z^{}'`.
2. In a clone at that commit, run `check_webui_sel.py` on the unpatched tree.
   Put each SEL-only file it lists, or the directory holding only such files,
   in `webui/sel-delete.txt`, and each file with SEL-only snippets in
   `webui/sel-snippets.txt` with their count. Delete the listed paths, run
   `strip_webui_sel.py` and `check_webui_sel.py`, and type-check with
   `npm ci && npx tsc -b`. Commit the deletions and the strip in the clone.
   If code around a removed snippet needs an edit to compile, make it without
   SEL-only text and leave it uncommitted.
3. Carry the `itsh-sel-free-bundle` plugin into `vite.config.ts` and replace
   everything below the header of `webui/sel.patch` with `git diff`, which
   then holds only the plugin and those edits.
4. Check that every `engines` range in `package-lock.json` accepts the current
   Node LTS release, and move the `node` image to it if one is newer.
5. Build the image and run `tests/itsh/webui_dir.py`.

## Exchange

The image compiles upstream's `exchange` feature (EWS, Autodiscover,
ActiveSync and MAPI over HTTP), as upstream's image has since 1.2.0. It is off
until `x:Exchange.enable` is set: `crates/http/src/request.rs` serves the
Exchange paths only when it is on.

When it is on, the Exchange address book (NSPI, the offline address book, EWS
`ResolveNames` and `FindPeople`, and ActiveSync's GAL search) follows
`allowDirectoryQueries` in the sharing settings, as JMAP `Principal/get` and
`Principal/query` and DAV principal search do. Scans go through
`DirectoryScan::open` (`crates/exchange/src/mapi/nspi/scan.rs`), which `Book`
wraps, and lookups of one address through `visible_ref` and `visible_key`. With
the flag off, an account finds only itself, its groups and the accounts shared
with it, unless it holds `sysAccountQuery`; with it on, every account finds
every other (see "Tenant scope" below). EWS `GetUserAvailability` answers
`ErrorMailRecipientNotFound` for an unknown address, so it shows whether an
address exists whatever the flag, as SMTP `RCPT TO` does.

Exchange has no permissions of its own. EWS, ActiveSync and MAPI apply the JMAP
ones instead: a data type is hidden from a login without its get permission
(`jmapEmailGet` for mail) since 1.2.2, and writes need its create, update and
destroy permissions since 1.2.3 (`crates/exchange/src/access.rs`). Sending needs
`emailSend`. A login that only IMAP permissions restrict still reaches its data
over Exchange.

EWS `GetMailTips` follows no sharing setting. Any login can ask it whether an
address exists and read the automatic reply another account has active.

Exchange submissions count against the login, and Exchange read receipts run
the DATA-stage hooks, both as described above. Read receipts queue without the
RCPT stage, so no recipient failure counts for them.

`tests/itsh/exchange.py` checks that neither EWS nor MAPI is served by default
and both are once `x:Exchange.enable` is set, and that EWS `ResolveNames` and
`FindPeople` find another account only with `allowDirectoryQueries` on. Both
checks hold on stock 1.4.0.

## Tenant scope

The same-tenant checks are `enterprise` code, so this build has none.
`shareFreeBusy` in the calendar settings, new in 1.2.0 and on by default, lets
any account read any other account's free/busy through JMAP
`Principal/getAvailability`, CalDAV scheduling and, with Exchange on, EWS
`GetUserAvailability` and ActiveSync `ResolveRecipients`.
`allowDirectoryQueries` in the sharing settings opens JMAP and DAV principal
lookups to every account and is the only setting that gates the Exchange address
book. A multi-tenant deployment needs both off. `listMailingLists`, off by
default, adds mailing lists to the JMAP principal lookups and only applies with
`allowDirectoryQueries` on. With Exchange on, `GetMailTips` answers across
tenants whatever these are set to. New shares stay within the owner's domains
(see "The sharing domain patch").

## Patches upstream absorbed

These were carried on 0.16 and are not on this branch.

**Header search.** On 0.16 a `HEADER` search unioned the value's tokens, so
Message-IDs sharing a domain all matched each other, and draft clients that
relocate a draft by Message-ID found every revision. 1.x indexes headers
differently and intersects the tokens (`crates/store/src/search/query.rs:613` at
1.4.0). `tests/itsh/header_search.py` passes on stock 1.4.0.

Header search is still opt-in. `Search.indexEmailFields` must include `headers`,
or no header terms are written and every `HEADER` search returns nothing.

**S3 transport retries.** Upstream retries transport errors, such as timeouts,
up to `maxRetries` since 1.1.1 (`crates/s3/src/retry.rs:82` at 1.4.0), for
writes as well as reads.

**OAuth sign-in with app passwords and API keys.** Upstream refuses both at
interactive sign-in and at device-code approval since 1.0.2
(`crates/http/src/auth/oauth/auth.rs:743` at 1.4.0, the same
`is_secondary_credential` check the 0.16 patch added).
`tests/itsh/oauth_scoped_credentials.py` passes on stock 1.4.0 for both. An API
key is a bearer credential that the password sign-in never accepts, so its
refusal there does not reach that check.

**Optional SCIM crates.** The 1.1.1 and 1.2.1 branches made `scim` an optional
dependency. Upstream does so itself since 1.2.3 (`crates/http/Cargo.toml` at
1.4.0) and dropped it from `crates/main/Cargo.toml`.

## Licensing and the build

The tree is dual licensed. Most files are `AGPL-3.0-only OR LicenseRef-SEL`, the
Exchange crates are `AGPL-3.0-only` since 1.2.4, and a small set is
`LicenseRef-SEL` only. At v1.4.0 there are 81 such files under `crates/`. 48 sit
behind a cargo feature this build does not enable, all of them behind
`enterprise`. The other 33 are the `scim` and `scim-proto` crates, which only
`enterprise` turns on, so neither crate is compiled here.

The other files in the compiled crates also hold 2509 SEL-only snippets
between `SPDX-SnippetBegin` and `SPDX-SnippetEnd`. All but two are already
excluded from this build: `DOMAIN_FLAG_SCIM_PROVISIONING` and
`DomainCache::allows_scim_provisioning` in `crates/common/src/auth/mod.rs`.
Every reader of the flag is behind `enterprise`, so this fork gates those two as
well, with the attribute above the `SnippetBegin` marker.

`Dockerfile.itsh` therefore builds **without** the `enterprise` feature. The
published image contains no SEL-licensed code and is AGPL-3.0-only, which is what
makes it redistributable. `.github/scripts/check_sel_gating.py` runs before every
image build and fails if upstream ever adds an SEL-licensed file or snippet that
is reachable in this build.

The check asks `cargo tree` which workspace crates this build compiles and with
which features, fails unless the ones left out are exactly `scim` and
`scim-proto`, and skips their files. It fails outright if `enterprise` or
`dev_mode` is on in any compiled crate, which a dependency edge can do without
touching `Dockerfile.itsh`. It then follows each SEL-only file's parent module
chain, inferred from the directory layout, and accepts a gate only when its
`cfg` is false for the features of the crate that holds the file, since features
are per crate. A file counts as SEL-only unless its header names the AGPL, alone
or in the dual license. A snippet needs such a gate on every item or statement
at its own indentation, either above it or leading its line, and a gate may span
lines; a snippet that opens by continuing a statement from outside it counts as
ungated. Gating on a feature the crate has on excludes nothing. A line naming
`SPDX-SnippetBegin` or `LicenseRef-SEL` in any form other than the file headers
and snippet markers upstream uses fails the check, so a marker cannot pass
unseen. A snippet whose code sits nested in a block opened before it counts as
ungated too.

A file pulled in by `include!` or `#[path]` escapes that directory inference, so
`Dockerfile.itsh` checks the binary itself as well: after the build,
`.github/scripts/check_dep_info.sh` reads the dep-info file cargo writes next to
it. It fails if the dep-info file is missing or lists nothing, or if a file it
lists names `LicenseRef-SEL` without naming the dual license or having the AGPL
as its first license identifier. The dep-info file holds what rustc read plus
the inputs build scripts declare with `rerun-if-changed`, such as
`resources/locales/i18n.yml` and the pages in `resources/html-templates/` that
`crates/common/build.rs` embeds. It misses what a build script or proc-macro
reads without declaring it. For workspace crates, pins cover that: the SEL check
fails unless their build scripts and local proc-macros are exactly
`BUILD_SCRIPT_CRATES` and `PROC_MACRO_CRATES`, by set and by the sha256 of each
build script, each module in its `build/` directory and each proc-macro source,
so new or changed build-time code fails until it is reviewed and re-pinned. A
third-party proc-macro that reads a file without declaring it, such as
`include-flate`'s `flate!`, which jieba-rs brings into the graph, is covered by
neither check. `.dockerignore` lets `check_dep_info.sh` into the build context,
along with the WebUI's scripts, lists and patch (see "The WebUI from source").

The feature set is upstream's image's without `enterprise`:
`sqlite postgres mysql rocks foundationdb s3 redis keep azure nats exchange`.
The runtime stage mirrors the musl stage of upstream's `Dockerfile.build`, so
the image is a drop-in for `stalwartlabs/stalwart:<version>-alpine`: it runs as
the `stalwart` user (2000), reads `/etc/stalwart/config.json`, keeps its data in
`/var/lib/stalwart` and has upstream's health check. The 0.16 images ran as
root with no default arguments; the 1.x layout follows upstream instead,
because deployments and the migration are written against upstream's image. The
gated features are inert without a licence key in any case.

Upstream's `Dockerfile` and `Dockerfile.build` are left untouched so they do not
conflict on rebase. `Dockerfile.itsh` drops the sccache machinery from
`Dockerfile.build`, which is not used here. Upstream dropped its own
FoundationDB machinery, a downloaded C client and a separate binary, in 1.2.0:
`foundationdb` now builds the native client in `crates/fdb` into the one
binary. The toolchain follows `Dockerfile.build` at v1.4.0 with every version
pinned: the Rust image upstream leaves at `rust:slim-trixie` is pinned to the
release that tag pointed to when 1.4.0 shipped, Zig is checked against the
digests published for it, and cargo-chef and cargo-zigbuild are installed from
crates.io with `--locked`.
Upstream builds cargo-zigbuild from a git commit, which release 0.24.1 contains.
Like upstream's, the runtime stage upgrades the base image's packages, so what it
installs is not pinned.
Every base image is pinned by digest as well as tag, the server build runs
with `--locked`, and `itsh-image.yml` pins every action to a commit SHA. The
dependency build (`cargo chef cook`) cannot: cargo-chef masks local crate
versions to 0.0.1 but leaves the lock's `http 1.4.0` reference to the local
`http` crate, so `--locked` always refuses it. Before cook runs any build
script, the build resolves and fetches its skeleton and fails unless every
third-party package's name, version, source and checksum matches
`Cargo.lock`, so cook's graph differs from the lock only in the local crates.
The check and the cook share one `RUN`, so the layer cache cannot keep a cooked
layer whose check did not run, and the cook runs `--offline` on what the checked
fetch cached.

Of the git dependencies in `[patch.crates-io]`, hickory-dns and rust-rocksdb are
mirrored at the locked SHAs in `itsh-cloud/hickory-dns` and
`itsh-cloud/rust-rocksdb`. If upstream's repositories become unavailable, point
those entries at the mirrors with `rev = "<sha>"`. rxing, which upstream added in
1.2.2, has no mirror yet.

Publishing this fork also satisfies AGPL-3.0 section 13, which requires offering
the corresponding source of a modified version that users interact with over a
network.

Patched files are `AGPL-3.0-only OR LicenseRef-SEL` or, in the Exchange crates,
`AGPL-3.0-only`; the modifications here are taken under AGPL-3.0-only.

## Acceptance scripts

Upstream removed its test suites from this repository in 1.0.0, including the
`tests` crate the 0.16 patches were tested in. `tests/itsh/` holds
scripts that check the patches and the absorbed fixes against a running server,
and `tests/itsh/plants/` holds planted cases that each build check must catch;
its `README.md` shows how to run both.

## Versioning

Tags are `v<upstream-version>-itsh.<n>`, for example `v1.4.0-itsh.1`. The
counter restarts at 1 for each new upstream base. Pushing such a tag builds and
publishes `ghcr.io/itsh-cloud/stalwart:<upstream-version>-itsh.<n>`, along with
a `sha-<commit>` tag.

`1.4.0-itsh.1` is a valid semantic version whose prerelease segment sorts our
builds correctly among themselves. It sorts below a bare `1.4.0`, which is
harmless because this image repository only ever holds builds from this fork.

## Rebasing onto a new upstream release

Rebase onto each upstream patch release within two weeks of its release, and
within three days when it fixes a security issue.

```sh
git fetch upstream --tags
git switch -c itsh/vX.Y.Z vX.Y.Z
git cherry-pick <every patch commit from the previous itsh branch>
```

Then run `python3 .github/scripts/check_sel_gating.py`, the unit tests above,
the scripts in `tests/itsh/` and the plants in `tests/itsh/plants/`, and tag
`vX.Y.Z-itsh.1`.

One build change is carried as code: the two `enterprise` gates on the SCIM flag
snippets in `crates/common/src/auth/mod.rs`. Drop them once upstream gates the
same code itself. The SEL check fails the image build if a new base needs more
of the same.

The recipient failure patch touches `handle_rcpt_to` and `rcpt_error` in
`crates/smtp/src/inbound/rcpt.rs`, adds `crates/smtp/src/inbound/login_limit.rs`
and an `origin` field to `SessionData` in `crates/smtp/src/core/mod.rs`, marks
the JMAP and Exchange submission sessions in
`crates/jmap/src/submission/set/queue.rs` and `crates/exchange/src/submit.rs`,
adds `is_rcpt_fail_limited` next to `is_rcpt_fail2banned` with its own
`KV_RATE_LIMIT_RCPT_AUTH` prefix in `crates/common/src/lib.rs`, and adds that
prefix to the rate limiter reset in
`crates/services/src/task_manager/tasks/maintenance.rs`. After rebasing, check
that `rcpt_error` is still the only caller of `is_rcpt_fail2banned`, that every
`SessionData::local` session that runs `handle_rcpt_to` on a user's behalf is
marked as a submission, that upstream has not taken prefix 200, and that the
reset still lists every `KV_RATE_LIMIT_*` prefix it should. At 1.4.0 the marked
sessions are the JMAP and Exchange submissions. `MdnSender`
(`crates/smtp/src/reporting/mdn.rs`) sends a user's read receipts but queues
without the RCPT stage, so no failure counts for it; the alarm and iMIP
sessions in `crates/services` send on the server's own behalf. For each
new locked SHA of the git dependencies, push a branch to its mirror.

The read receipt hook patch adds `crates/smtp/src/reporting/mdn_hooks.rs` and
calls it from `MdnSender::send`. After rebasing, check that `MdnSender` still
queues without `queue_message` and is still the only sender of read receipts.
Drop the patch once upstream runs the hooks for read receipts itself.

The mailbox sharing patch is `check_share_right` in
`crates/jmap/src/mailbox/set/validate.rs`, called from `prepare` in
`crates/jmap/src/mailbox/set/writer.rs`. After a rebase, check whether it is
still needed. The mailbox role patch adds a second check there, one in
`validate_mailbox_create` in
`crates/imap/src/op/create.rs` and the share right in `ROLE_RIGHTS` in
`crates/imap/src/op/metadata/set.rs`. After rebasing, check that every caller of
`Mailbox::set_role` and `with_role` keeps the rule.

The sharing domain patch adds `crates/common/src/sharing/grantee.rs` and calls
it where upstream looks a new grantee up before its tenant check, plus in
`handle_set_acl`, in EWS `member_changes` and `write_delegates`. After rebasing,
look for new code that adds an `AclGrant` from a request, and check that each
place still answers an unknown account as `Grantees` callers do.

The credential limits patch sits in `secondary_credentials` and
`update_credential` in `crates/jmap/src/registry/mapping/account/secondary.rs`
and in `Account`'s `prepare` in
`crates/jmap/src/registry/mapping/principal/mod.rs`. After rebasing, check that
every method that creates or changes a credential keeps the rule.

The sign-in patch adds `signed_in_access_token`, `verified_access_token` and
`credential_version` in `AccessScope`, and removes `access_token_from_account`.
After rebasing, check that every sign-in that verifies a stored secret calls
`verified_access_token` and every directory sign-in `signed_in_access_token`,
that nothing else writes to the access token cache, and that `hash_account`
covers every account field `build_access_token` reads. Check too whether the
patch is still needed.

The request login patch adds `recheck_access_token` next to
`refresh_access_token` and calls it after `fetch_body` and in the call loop of
`handle_jmap_request`. ActiveSync `Sync` and `Ping` call `assert_session_access`
after their wait, and `account` calls `matches_credential_of`. After rebasing,
look for new callers of `fetch_body` that act for an `AccessToken`, and check
that the call is still the last step before `RequestDispatch::run` and whether
the patch is still needed.

The WebUI loader patch branches at the top of `WebApplicationManager::unpack`
and adds `walk_directory`, splitting `check_manifest` out of `verify_manifest`.
After rebasing, check that `serve` still only looks a request path up in the
routes' resource map and never joins it to a filesystem path, which is what
keeps a request inside the directory, and that every manifest rule upstream
adds lands in `check_manifest`. The walk repeats the zip loop's rules for each
file (the manifest withheld, `oauth-client.json` read as the template, the
top-level `index.html` kept for rewriting), so a file rule upstream adds to the
zip loop must be mirrored in `walk_directory`. Drop the patch once upstream
serves a directory itself. A new WebUI release is a separate bump (see "Bumping
the WebUI").

When upstream changes `Dockerfile.build`, carry its toolchain versions into
`Dockerfile.itsh` and keep them pinned: a fixed Rust image tag, Zig digests from
`https://ziglang.org/download/index.json`, and released versions of cargo-chef
and cargo-zigbuild.

Upstream workflows removed on this branch: `ci.yml`, `ci-macos.yml`,
`scorecard.yml`, `trivy.yml`, `ci-retry.yml`, `auto-close-issues.yml` and
`auto-redirect-discussions.yml`. `ci.yml` and `ci-macos.yml` trigger on `v*.*.*`,
which our tags match, and expect signing and registry credentials this fork does
not have. The two `auto-*` workflows would close every issue opened on this fork
and point every discussion at upstream's support portal. Upstream removed
`test.yml` in 1.0.0 together with the tests.

## Contributing upstream

The recipient failure patch changes upstream's abuse policy for authenticated
sessions rather than fixing a defect, so it is not offered upstream as is.
Upstream `CONTRIBUTING.md` accepts only small, self-contained fixes and requires
a signed contributor license agreement, so the fork is maintained here instead.
