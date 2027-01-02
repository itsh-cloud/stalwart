# Acceptance scripts

Upstream removed its test suites from this repository in 1.0.0, so this
fork checks its patches, and the upstream fixes that replaced earlier patches,
with these scripts against a running server. They use the Python standard
library only. Each prints one line per check and exits non-zero if any fails.

| Script | Checks |
|--------|--------|
| `credential_limits.py` | an app password or API key cannot manage its own account's credentials, while an administrator's API key manages other accounts |
| `exchange.py` | Exchange is off by default; when on, its address book follows `allowDirectoryQueries` and its submissions count against the login |
| `header_search.py` | `SEARCH HEADER Message-ID` matches the whole value, not any one token |
| `mailbox_role.py` | a sharee needs the share right to give a mailbox a role, over JMAP and IMAP |
| `mailbox_sharing.py` | a sharee needs the share right to set permissions on a mailbox it creates |
| `mdn_hooks.py` | read receipts sent with `MDN/send` or over EWS run the DATA-stage MTA hooks |
| `oauth_scoped_credentials.py` | an app password or API key cannot authorize an OAuth client |
| `rcpt_fail_limit.py` | failed recipients of a login are limited per login, not per IP |
| `sharing_domains.py` | a new share needs a grantee with an address in one of the owner's domains, over JMAP, DAV, IMAP and EWS |
| `webui_dir.py` | an Application whose `resourceUrl` names a directory is served from it, also after a restart on a changed image |

`rcpt_fail_limit.py` and `exchange.py` change the server's abuse ban rate and
recipient stage settings. `exchange.py` also turns Exchange on and changes
`allowDirectoryQueries` in the Sharing settings. `mdn_hooks.py` registers an
MTA hook while it runs and turns Exchange on for its last case, then off.
`sharing_domains.py` turns Exchange and `allowDirectoryQueries` on while it runs,
then off. Run `exchange.py` last, since it expects Exchange off and leaves it on.
`webui_dir.py` adds an Application. Every other script creates accounts. Use a
scratch server only.

## Start a server

Any build works, the published image or one built from `Dockerfile.itsh`. The
data store setting is the only configuration needed, and the recovery
administrator stands in for an admin account:

```sh
mkdir -p etc data && chmod 777 etc data
echo '{"@type":"RocksDb","path":"/var/lib/stalwart/"}' > etc/config.json
docker run -d --name stalwart-acceptance \
  -e STALWART_RECOVERY_ADMIN=admin:admin-secret \
  -v "$PWD/etc:/etc/stalwart" -v "$PWD/data:/var/lib/stalwart" \
  <image>
```

The server creates its default listeners on the first start.

## Run

Run the scripts in the server's network namespace. The management API is then
reached on loopback, which the server always allowlists, and SMTP on the
container's own address, which it does not. `rcpt_fail_limit.py` and
`exchange.py` need both: they check whether the client address gets banned and
must still reach the API to undo a ban.

```sh
docker run --rm --network container:stalwart-acceptance \
  -v "$PWD/tests/itsh:/t:ro" -e STALWART_URL=http://127.0.0.1:8080 \
  python:3.13-alpine sh -c 'STALWART_HOST=$(hostname -i) python /t/<script>.py'
```

`common.py` lists the environment variables, and `mdn_hooks.py` also reads
`HOOK_PORT`. The defaults match the command above and the server's default
listeners. A script ends with `PASS` when every check holds.

`webui_dir.py` runs twice, the second time on an image built from the first
whose WebUI index differs:

```sh
printf 'FROM %s\nUSER root\nRUN echo "<!-- itsh-webui-dir-changed -->" >> /opt/stalwart/webui/index.html\nUSER stalwart\n' \
  <image> | docker build -t stalwart-webui-changed -
```

Run it, replace the server with a container of `stalwart-webui-changed` on
the same `etc` and `data` directories, and run it again with `--restarted`.

Remove the container and the `etc` and `data` directories afterwards.

## Check plants

`plants/` holds planted cases for the checks that guard the image build. Each
script plants what its check must catch, next to clean cases it must let
through, prints one line per case and exits non-zero if any case goes the
wrong way. Run them from the repository root after every rebase.

| Script | Checks | Needs |
|--------|--------|-------|
| `sel_gating.sh` | `.github/scripts/check_sel_gating.py` | bash, cargo, python3 |
| `dep_info.sh` | `.github/scripts/check_dep_info.sh` | sh |
| `lock_layout.sh` | the lock check and the offline dependency build share one `RUN` in `Dockerfile.itsh` | sh |
| `lock_trip.sh` | the lock check stops a build whose locked dependencies differ | docker |
| `webui_sel.sh` | `.github/scripts/check_webui_sel.py` | sh, python3 |
| `webui_strip.sh` | `.github/scripts/strip_webui_sel.py` | sh, python3 |

```sh
tests/itsh/plants/sel_gating.sh
tests/itsh/plants/dep_info.sh
tests/itsh/plants/lock_layout.sh
tests/itsh/plants/lock_trip.sh
tests/itsh/plants/webui_sel.sh
tests/itsh/plants/webui_strip.sh
```

`lock_trip.sh` builds the image's builder stage up to the dependency build, so
it takes a few minutes. `DOCKER` names another docker command if needed. Its
clean case is the image build itself, which runs the same check.
