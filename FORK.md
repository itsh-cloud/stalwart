# ITSH fork of Stalwart

This fork tracks upstream [stalwartlabs/stalwart](https://github.com/stalwartlabs/stalwart)
and carries four behavioural patches, security fixes backported from upstream
1.0.0 and 1.2.1, and build changes. Everything else is upstream.

Base: **v0.16.27**. Branch: **`itsh/v0.16.27`**. This is the last 0.16 release and the
source version `stalwart-migrate` requires for the move to 1.x.

Previous bases: v0.16.26 on `itsh/v0.16.26`, v0.16.25 on `itsh/v0.16.25`, v0.16.19 on
`itsh/v0.16.19` and v0.15.5 on `itsh/v0.15.5`, kept for the rollback images.

## The header search patch

`crates/store/src/search/query.rs` makes an IMAP/JMAP header search **intersect**
the query's tokens instead of unioning them.

Both the write and query sides tokenise a header value with `SpaceTokenizer`,
which splits on every non-alphanumeric character, and index one term per token
as `"<header-name> <token>"`. The query side then merged those term bitmaps with
`is_union = true`, so a message matched when it shared **any single token** with
the query. `SearchOperator::Equal` was accepted from the caller and then
discarded in that branch, so it had no effect.

The practical consequence is that Message-IDs sharing a domain all collide.
`<alpha@example.com>` tokenises to `[alpha, example, com]`, and any other
Message-ID ending in `@example.com` shares two of those three tokens, so it
matches. A value that was never indexed at all, such as
`<nonexistent@example.com>`, also matches.

This breaks mail clients that re-append a draft on every autosave under a new
Message-ID and then relocate it with `UID SEARCH HEADER Message-ID`. All
revisions share the client's Message-ID domain, so the search returns every
revision still in the folder instead of exactly one. With a single revision the
result is accidentally correct, which is why short messages appear to work and
longer compose sessions, where revisions accumulate, fail reliably.

RFC 3501 defines `HEADER <field> <value>` as matching when the header *contains*
the value, so requiring every token of the value to be present is both a closer
reading of the spec and a strict improvement on a union.

### Scope and cost

- `SearchField::is_json()` matches only `EmailSearchField::Headers`, so nothing
  outside header search changes.
- Only the internal store backend is touched. The Elasticsearch, Meilisearch,
  PostgreSQL and MySQL backends have separate implementations and are untouched.
- Indexed terms are unchanged, so **no reindex is required**. The patch changes
  how existing terms are combined at query time, not what is written.
- `merge_bitmaps` already implemented intersection and is used that way
  elsewhere, so this selects an existing code path rather than adding one.

### Residual behaviour

Term indexing carries no position information, so a header whose token set is a
superset of the query's still matches. Two values built from the same tokens in
a different order are also indistinguishable. Both are far narrower than the
previous union and neither affects Message-ID relocation, where revisions differ
in the local part.

### Accepting the change

Header search is opt-in. `storage.search-index.email.fields` must be set and
must include `email-headers`, because the indexing path has no "empty means index
everything" fallback for headers. Without it no header terms are written at all
and every `HEADER` search returns nothing, which looks like a broken patch rather
than a missing setting. Note the `storage.` prefix: `search-index.email.fields`
is silently accepted and never read.

Against a scratch mailbox, append three messages with Message-IDs
`<alpha@aaa.example>`, `<beta@aaa.example>` and `<gamma@zzz.invalid>`, then:

```
SEARCH HEADER Message-ID <alpha@aaa.example>        -> 1
SEARCH HEADER Message-ID <beta@aaa.example>         -> 2
SEARCH HEADER Message-ID <gamma@zzz.invalid>        -> 3
SEARCH HEADER Message-ID <nonexistent@aaa.example>  -> (no results)
```

Before the patch the first, second and fourth each returned both message 1 and
message 2.

The client-shaped version of the same check: append several messages whose
Message-IDs differ only in the local part, as a draft client does on each
autosave. Before the patch every one of them matches all of the others; after it
each resolves to exactly one message.

`SEARCH HEADER Message-ID aaa` still matches both `<alpha@aaa.example>` and
`<beta@aaa.example>`, which is correct: both headers do contain that token.

## The S3 retry patch

`crates/store/src/backend/s3/mod.rs` gives transport failures the same retry
budget that HTTP 5xx responses already had.

Upstream retries a 5xx status up to `maxRetries` times with exponential backoff,
but a transport failure (connect timeout, total-request timeout, a reset
mid-upload) leaves through `.map_err(into_error)?` on the first attempt, so the
budget only ever applied to requests that reached a server-side decision. A blob
write sits on the SMTP DATA path, so one timed-out PUT refuses the message with
`451 4.3.5` and it is never queued: the sending client keeps it and nothing
retries server-side.

All four call sites are covered, `get_blob`, `put_blob`, the `verifyAfterWrite`
HEAD and `delete_blob`, via two helpers: `consume_retry` for the shared backoff
and `retry_or_fail` for the budget decision.

### Scope and cost

Only transport-class errors are retried, matched positively as
`S3Error::Reqwest | S3Error::Io | S3Error::Http`. A deterministic fault such as a
signing, URL or encoding error surfaces immediately rather than spending the
budget asleep before returning the identical error. `S3Error` is
`#[non_exhaustive]`, so a positive list is the safe shape: a transport variant
added upstream falls back to today's fail-fast behaviour instead of silently
retrying something deterministic.

Every retried operation is idempotent. Object keys are content-derived, so a
repeated PUT writes identical bytes.

`rust-s3` (0.38 since v0.16.26) retries underneath this one only for commands it
treats as replay-safe. `RETRIES` defaults to 1 and Stalwart never calls
`set_retries`, so `get_blob` and the `verifyAfterWrite` HEAD make up to two HTTP
attempts per outer attempt with a 1s sleep between them, while `put_blob` and
`delete_blob` make one: this patch is the only retry on a blob write. Worst-case
wall time is therefore driven by the configured request `timeout` and multiplies
with it, not by the backoff, which totals 7s at `maxRetries: 3`.

### Residual behaviour

A transport failure that is retried and then succeeds emits no event, so
`store_s3_error` counts terminal failures only. That is the useful definition for
alerting, at the cost of no signal for transient trouble that was absorbed. The
histograms that would show it as latency, `STORE_BLOB_WRITE_TIME` and
`STORE_BLOB_READ_TIME`, sit in the enterprise-only set in
`crates/trc/src/ipc/metrics.rs` and are unavailable on this build. Adding a
counter would mean editing `crates/trc/src/event/enums.rs` and `enums_impl.rs`,
both marked auto-generated, and bumping `TOTAL_EVENT_COUNT`, which sizes fixed
arrays and bitsets. That is why the blind spot is recorded here rather than
closed.

Nothing cancels the retry loop when a client disconnects: `handle_conn` wraps
only the socket read in a timeout, not `ingest`. A client that gives up mid-write
leaves the server to finish and queue the message anyway, so a resend can deliver
twice. Keeping the request `timeout` low bounds this.

## The OAuth scoped-credential patch

`crates/http/src/auth/oauth/auth.rs` refuses to authorize an OAuth client when
the login used an app password or an API key.

Both login types on `POST /api/auth`, the authorization-code login and the
device-code approval, authenticate with `Credentials::Basic`, which accepts app
passwords. The authorization they record holds only the account id, and the
access and refresh tokens later issued from it carry no credential reference. A
token obtained this way therefore has the account's full permissions, whatever
`Disable` or `Replace` permissions the credential was created with, and revoking
the credential does not end it.

Both arms now authenticate through `authenticate_primary`, which rejects an
access token that is not on the account's primary scope
(`AccessToken::is_secondary_credential` in `crates/common/src/auth/access_token.rs`).
The client receives `LoginResponse::Failure`, the same response as a wrong
password, after the same random delay.

### Scope and cost

- Only the two `/api/auth` arms change. Authorization codes and device approvals
  are created nowhere else, and `/auth/token` only redeems them or refreshes an
  existing token.
- Primary-password logins, including MFA and master-user impersonation, are
  unaffected, as are app passwords and API keys on IMAP, POP3, SMTP,
  ManageSieve, JMAP, DAV and the management API.
- API keys cannot reach this path through the `Basic` branch of
  `authenticate`, which does not parse them. The check covers them regardless.
- The refusal is applied after `authenticate` returns, so it does not count
  towards the authentication ban rate, and it is logged as `auth.error` rather
  than `auth.failed`.
- `is_secondary_credential` is `scope_idx > 0`, the test `assert_is_valid`
  already uses to tell a secondary credential from the primary one.

### Residual behaviour

Tokens issued before the patch stay valid until the account's primary password
changes or the OAuth token key is rotated. A refresh token used within the
renewal window is replaced by a new one, so such a token does not lapse on its
own while it keeps being refreshed.

### Accepting the change

`tests/src/system/oidc.rs` creates an app password, confirms it authenticates
over HTTP, and asserts that it is refused for both an authorization code and a
device-code approval while the account password still succeeds. Run it with
`STORE=RocksDb cargo test -p tests --lib system::system_tests -- --exact`. A unit
test in `access_token.rs` pins `is_secondary_credential` for primary, admin,
renewed and scoped tokens.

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
(a day by default). A login over that rate is refused with `451 4.3.0` and
disconnected, and every later `RCPT TO` from that login is refused the same way
before any lookup until the window ends. No IP is blocked on this path.

The counter has its own key prefix, `KV_RATE_LIMIT_RCPT_AUTH` (28). The
per-recipient counter's keys are bytes the client supplies, and a quoted local
part can carry any of them, so a shared prefix would let an unauthenticated
sender exhaust any login's limit.

### Scope and cost

- Unauthenticated sessions keep the IP and per-recipient ban unchanged.
- Allowlisted IPs are exempt, as before. That includes loopback, which the
  internal sessions used by JMAP submission, iMIP and alarms connect from, so
  they behave exactly as upstream.
- The per-session `maxFailures` limit applies to both paths unchanged.
- Resetting the rate limiters (`crates/services/src/task_manager/maintenance.rs`)
  clears the per-login counters too.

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

Both checks fail open on a rate-store error, as upstream's IP check does.

### Accepting the change

`rcpt_fail_limit` in `tests/src/smtp/inbound/rcpt.rs` covers the unauthenticated
ban, a forged recipient that spells a login's counter key, the authenticated
refusal without a ban, the refusal of a reconnecting login, an unaffected second
login on the same IP, and an allowlisted IP. Run it with
`STORE=RocksDb cargo test -p tests --lib smtp::inbound::rcpt`. A unit test pins
the one-hour window:
`cargo test -p common --lib network::security::rcpt_auth_tests`.

## Fixes backported from 1.0.0 and 1.2.1

Security fixes from upstream 1.0.0 and 1.2.1 are ported to this branch. Each
behaves as the upstream fix does and drops out on a move to 1.2.1 or later.

IMAP strings with a CR or LF went out raw. `quoted_string` in
`crates/imap-proto/src/protocol/mod.rs` escaped only `\` and `"`, while JMAP
`Mailbox/set` accepts a name with an interior line break, so a shared mailbox's
name could inject lines into the sharee's `LIST`, `STATUS`, `ACL` or `QUOTA`
responses. `quoted_string` now sends such a string as a literal.

Custom keywords reached `FLAGS` unchecked in the same way. As in 1.0.0, JMAP
`Email/set`, `Email/copy` and `Email/import` refuse a keyword that is not an
IMAP atom, Sieve drops it, and `FLAGS` leaves it out, which also covers
keywords already stored. IMAP still accepts such flags, as upstream does. Also
from 1.0.0, quoted strings, string literals, `BINARY` text and `PREVIEW` drop
NUL. Message bytes in `BODY[]` and `RFC822` items are sent unchanged.

`x:AppPassword/set` and `x:ApiKey/set` found a credential by id whatever its
type. In `crates/jmap/src/registry/mapping/account.rs` either call could
therefore update the account password, or clear its TOTP, without the current
secret that `x:AccountPassword/set` requires, and either type could update or
destroy the other's credentials. Updates and destroys now match only a
credential of the type named by the method.

A `shareWith` pointer patch such as `"shareWith/<id>/mayShare"` skipped the share
right. `crates/jmap/src/mailbox/set.rs` refused `shareWith` without it only when
the whole property was set, so a sharee with the rename right but not the share
right could change a mailbox's permissions. Pointer patches into `shareWith` now
need the share right too.

Run the tests with:

```sh
cargo test -p imap_proto --lib
STORE=RocksDb RUST_MIN_STACK=16777216 cargo test -p tests --lib \
  system::credential_scope::secondary_credential_set_stays_within_its_type -- --exact
STORE=RocksDb RUST_MIN_STACK=16777216 cargo test -p tests --lib \
  jmap::mail::share_right::share_with_pointer_patch_needs_share_right -- --exact
STORE=RocksDb RUST_MIN_STACK=16777216 cargo test -p tests --lib \
  imap::shared_strings::shared_mailbox_strings_cannot_inject_lines -- --exact
```

## Licensing and the build

The tree is dual licensed. Most files are `AGPL-3.0-only OR LicenseRef-SEL`, and
a small set is `LicenseRef-SEL` only. At v0.16.27 there are 52 such files under
`crates/`. 19 sit behind a cargo feature this build does not enable:
`enterprise` for all but one, and `dev_mode`/`test_mode` for
`crates/common/src/telemetry/metrics/test_data.rs`. The other 33 are the `scim`
and `scim-proto` crates added in 0.16.20, which upstream depends on
unconditionally. Every use of `scim` is already behind `enterprise`, so this
fork makes it an optional dependency of `http` and `main` that only
`enterprise` turns on, and neither crate is compiled here.

Dual-licensed files in the compiled crates also hold 118 SEL-only snippets
between `SPDX-SnippetBegin` and `SPDX-SnippetEnd`. All but three are already
excluded from this build: the SCIM provisioning flag and
`DomainCache::allows_scim_provisioning` in `crates/common/src/auth/mod.rs`, and
the lines in `crates/common/src/cache/principals.rs` that set it. Every reader
of the flag is itself behind `enterprise`, so this fork gates those three as
well, with the attribute above the `SnippetBegin` marker.

`Dockerfile.itsh` therefore builds **without** the `enterprise` feature. The
published image contains no SEL-licensed code and is AGPL-3.0-only, which is what
makes it redistributable. `.github/scripts/check_sel_gating.py` runs before every
image build and fails if upstream ever adds an SEL-licensed file or snippet that
is reachable in this build.

The check asks `cargo tree` which workspace crates this build compiles, fails
unless the ones left out are exactly `tests`, `scim` and `scim-proto`, and skips
their files. It then resolves each SEL-only file's real parent module chain and
accepts a gate only when its `cfg` is false for the feature set in
`Dockerfile.itsh`. A snippet needs such a gate on every item or statement at its
own indentation. Gating on a feature we *do* enable excludes nothing: the three
`crates/store/src/backend/composite/*.rs` files carry an inner
`#[cfg(any(feature = "postgres", feature = "mysql"))]`, and both are enabled
here, so they are safe solely because their parent `composite` module is gated.
The check is negative-tested against planted ungated files and snippets
(including a bare block and a method-chain link), a snippet whose second item is
ungated, gates on an enabled feature, on `not(enterprise)` and on
`any(enterprise, postgres)`, and a truncated `cargo tree`.

The feature set is otherwise identical to upstream's image. The runtime stage is
slimmer than upstream's musl one in `Dockerfile.build`: it runs as root, with no
`setcap`, `CMD`, `WORKDIR`, `HEALTHCHECK` or `curl`, so the deployment supplies
the arguments, the data directory and the probes. The gated features are inert
without a licence key in any case.

Upstream's `Dockerfile` and `Dockerfile.build` are left untouched so they do not
conflict on rebase. `Dockerfile.itsh` drops the sccache and FoundationDB
machinery from `Dockerfile.build`, neither of which is used here.

Publishing this fork also satisfies AGPL-3.0 section 13, which requires offering
the corresponding source of a modified version that users interact with over a
network.

Patched files are `AGPL-3.0-only OR LicenseRef-SEL`; the modifications here are
taken under AGPL-3.0-only.

## Versioning

Tags are `v<upstream-version>-itsh.<n>`, for example `v0.16.19-itsh.1`. The
counter restarts at 1 for each new upstream base. Pushing such a tag builds and
publishes `ghcr.io/itsh-cloud/stalwart:<upstream-version>-itsh.<n>`, along with
a `sha-<commit>` tag.

`0.16.19-itsh.1` is a valid semantic version whose prerelease segment sorts our
builds correctly among themselves. It sorts below a bare `0.16.19`, which is
harmless because this image repository only ever holds builds from this fork.

## Rebasing onto a new upstream release

```sh
git fetch upstream --tags
git switch -c itsh/vX.Y.Z vX.Y.Z
git cherry-pick <every patch commit from the previous itsh branch>
```

Two build changes are carried as code: `scim` as an optional dependency in
`crates/http/Cargo.toml` and `crates/main/Cargo.toml`, and the three
`enterprise` gates on the SCIM flag snippets. Drop either once upstream gates
the same code itself. The SEL check fails the image build if a new base needs
more of the same.

The patched hunk in `crates/store/src/search/query.rs` was byte-identical
between v0.15.5 and v0.16.27 (blob `171ca4a6`), so the cherry-pick applied
cleanly. Re-run the acceptance check above afterwards, then tag `vX.Y.Z-itsh.1`.

The header search patch is **more** necessary at 0.16 than at 0.15. v0.16.19
removed the `ContentType`/`Received` gate in
`crates/email/src/message/index/search.rs`, so every non-address header is now
raw-tokenised into the `Headers` field and the union bug over-matches across
more headers than it did at 0.15.5.

It does **not** survive into 1.0: on `upstream/v1.0.0`,
`crates/store/src/search/query.rs` contains neither `is_json` nor
`merge_bitmaps`, and the directory gains `codec.rs`/`tokenize.rs` while losing
`bm_u32.rs`/`bm_u64.rs`. The fix has to be re-derived against that structure.

The S3 retry patch touches `crates/store/src/backend/s3/mod.rs` only. Check after
rebasing that upstream has not adopted its own transport retry, in which case the
patch should be dropped rather than merged, and that `S3Error` has gained no new
transport-class variant the positive match in `retry_or_fail` would miss.

The OAuth scoped-credential patch touches `handle_login_request` in
`crates/http/src/auth/oauth/auth.rs` and adds one accessor to `AccessToken`.
After rebasing, check that no new code path stores an authorized OAuth code, and
drop the patch if upstream starts binding issued tokens to the credential that
authorized them.

The authenticated recipient failure patch touches `handle_rcpt_to` and
`rcpt_error` in `crates/smtp/src/inbound/rcpt.rs` and adds
`is_rcpt_fail_limited` next to `is_rcpt_fail2banned`, with its own
`KV_RATE_LIMIT_RCPT_AUTH` prefix in `crates/common/src/lib.rs`, which
`crates/services/src/task_manager/maintenance.rs` also clears. After rebasing,
check that `rcpt_error` is still the only caller of `is_rcpt_fail2banned`, that
upstream has not taken 28 for another `KV_*` prefix, and that the rate limiter
reset still lists every `KV_RATE_LIMIT_*` prefix.

Upstream workflows removed on this branch: `ci.yml`, `scorecard.yml`,
`trivy.yml`, `ci-retry.yml`, `auto-close-issues.yml`, `auto-close-prs.yml` and
`auto-redirect-discussions.yml`. `ci.yml` triggers on `v*.*.*`, which our tags
match, and expects signing and registry credentials this fork does not have. The
three `auto-*` workflows hardcode `allowedAuthors = ['mdecimus']` and would close
every issue, pull request and discussion opened on this fork. `test.yml` is kept:
it is `workflow_dispatch` only and is useful for exercising the patch.

`Dockerfile.itsh` changes at 0.16: the `stalwart-cli` build steps are gone (the
CLI moved to `stalwartlabs/cli`), `resources/docker/entrypoint.sh` no longer
exists so the server binary is the entrypoint directly, and `WORKDIR`/`VOLUME`
on `/opt/stalwart` are dropped since the data directory is supplied by the
deployment. `git` plus `CARGO_NET_GIT_FETCH_WITH_CLI`, `CARGO_NET_RETRY` and
`AWS_LC_SYS_PREBUILT_NASM` are added, matching what upstream's own CI sets for
the `opentelemetry` git dependencies in `crates/common/Cargo.toml`. The Rust
image, Zig, cargo-chef and cargo-zigbuild are the versions upstream's
`Dockerfile.build` pinned at v0.16.25. At v0.16.26 upstream moved to Zig 0.17.0,
an unpinned Rust image and a cargo-zigbuild built from an unreleased commit; this
build stays on the 0.16.25 toolchain until those are released and pinnable.
Both base images are pinned by digest as well as tag (the runtime stage on
Alpine 3.24.4, which the `0.16.27-itsh.2` image was built on), the server build
runs with `--locked`, and the workflows pin every action to a commit SHA. The
dependency build (`cargo chef cook`) cannot: cargo-chef masks local crate
versions to 0.0.1 but leaves the lock's `http 0.16.27` reference to the local
`http` crate, so `--locked` always refuses it. Unlocked, cook resolves the
same third-party graph as the lock and only repairs that entry; the server
build is locked.

The `opentelemetry` git dependencies point at `itsh-cloud/opentelemetry-rust`,
branch `stalwart-0.16`, at the revision upstream's 0.16 lockfile pins
(`ae66e97b`). Upstream's own `stalwartlabs/opentelemetry-rust` is no longer
public, so no 0.16 release builds from source against it. Upstream dropped it
after v1.0.0.

hickory-dns is mirrored at the locked SHA (`f8b92b17`) in
`itsh-cloud/hickory-dns`, branch `stalwart/0.26`. If upstream's repository
becomes unavailable, point the `[patch.crates-io]` entries at the mirror with
`rev = "<sha>"`, as for OpenTelemetry.

## Contributing upstream

The header search and S3 retry patches are not offered upstream. Upstream
`CONTRIBUTING.md` requires vouched contributor status and a signed licensing
agreement, so the fork is maintained here instead.

The authenticated recipient failure patch changes upstream's abuse policy for
authenticated sessions rather than fixing a defect, so it is not offered
upstream as is.

The OAuth scoped-credential patch is a security fix. It belongs with upstream's
security process in `SECURITY.md`, not in a pull request.
