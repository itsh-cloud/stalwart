#!/usr/bin/env python3
"""Checks that an Application whose resourceUrl names a directory is served from it.

The image ships the WebUI at /opt/stalwart/webui/. Pointing an Application at
that directory must serve it as an unpacked bundle would be served: the index
with the base href and the OAuth meta tags rewritten, every asset it loads, and
neither the manifest nor the OAuth client document as plain files. A file that
changed between two images must be served after a restart without a refresh,
since there is no cached bundle to prefer over the directory.

Run it once, then restart the server on an image whose index.html ends with
MARKER, keeping the data directory, and run it again with --restarted. The
first run creates the Application, unpacks it with the UpdateApps action and
checks that the index lacks MARKER; the second changes nothing on the server
and checks that the index has it.

  WEBUI_URL     resourceUrl to check, default file:///opt/stalwart/webui/
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.request

from common import URL, check, create, finish, jmap

WEBUI_URL = os.environ.get("WEBUI_URL", "file:///opt/stalwart/webui/")
PREFIX = "itsh-webui-dir"
DESCRIPTION = "webui_dir.py acceptance"
CLIENT_ID = "webui-dir-acceptance"
SCOPE = "openid"
MARKER = "<!-- itsh-webui-dir-changed -->"


def get(path: str) -> tuple[int, bytes, dict[str, str]]:
    """GET path under the prefix, with the header names in lower case."""
    try:
        with urllib.request.urlopen(f"{URL}/{PREFIX}/{path}", timeout=30) as response:
            status, body, headers = response.status, response.read(), response.headers
    except urllib.error.HTTPError as err:
        status, body, headers = err.code, err.read(), err.headers
    return status, body, {name.lower(): value for name, value in headers.items()}


def main() -> None:
    if sys.argv[1:] not in ([], ["--restarted"]):
        sys.exit("usage: webui_dir.py [--restarted]")
    restarted = sys.argv[1:] == ["--restarted"]

    apps = jmap("x:Application/get", {})["list"]
    app = next((a for a in apps if a["description"] == DESCRIPTION), None)
    if restarted:
        if app is None:
            sys.exit("no Application from a first run: run webui_dir.py without --restarted first")
    else:
        if app is None:
            create("Application", {
                "enable": True,
                "description": DESCRIPTION,
                "resourceUrl": WEBUI_URL,
                "urlPrefix": {f"/{PREFIX}": True},
                "oauthClientId": CLIENT_ID,
                "oauthScopes": {SCOPE: True},
            })
        elif app["resourceUrl"] != WEBUI_URL:
            sys.exit(f"Application {app['id']} serves {app['resourceUrl']}, not {WEBUI_URL}")
        # Saving an Application does not unpack it; this action or a restart does.
        create("Action", {"@type": "UpdateApps"})

    status, body, headers = get("")
    check(status == 200 and headers.get("content-type", "").startswith("text/html"),
          f"/{PREFIX}/ serves the index (HTTP {status})")
    page = body.decode(errors="replace")
    check(f'<base href="/{PREFIX}/"' in page, "the index carries the prefix as its base href")
    check(f'<meta name="oauth-client-id" content="{CLIENT_ID}"' in page,
          "the index carries the Application's OAuth client id")
    check(f'<meta name="oauth-scopes" content="{SCOPE}"' in page,
          "the index carries the Application's OAuth scopes")
    check("no-cache" in headers.get("cache-control", ""), "the index is not cached")
    if restarted:
        check(MARKER in page, "after a restart on the second image the index is the changed one")
    else:
        check(MARKER not in page, "the index is not yet the changed one")

    assets = re.findall(r'(?:src|href)="\./(assets/[^"]+)"', page)
    check(any(a.endswith(".js") for a in assets) and any(a.endswith(".css") for a in assets),
          f"the index loads scripts and a stylesheet ({len(assets)} assets)")
    types = {"js": "application/javascript", "css": "text/css"}
    for asset in assets:
        status, body, headers = get(asset)
        wanted = types.get(asset.rsplit(".", 1)[-1], "")
        check(status == 200 and bool(body) and headers.get("content-type", "").startswith(wanted),
              f"{asset} is served (HTTP {status}, {headers.get('content-type')})")

    status, body, headers = get("settings/some/route")
    check(status == 200 and body.decode(errors="replace") == page,
          "an unknown path falls back to the index")
    for hidden in ("stalwart-app.json", ".vite/manifest.json"):
        status, body, headers = get(hidden)
        check(not headers.get("content-type", "").startswith("application/json"),
              f"{hidden} is not served (HTTP {status}, {headers.get('content-type')})")

    # Without a template the request falls through to the index. With one it is
    # answered from the template, or refused for an origin the server does not trust.
    status, body, headers = get("oauth-client.json")
    if headers.get("content-type", "").startswith("application/json"):
        uris = json.loads(body).get("redirect_uris", [])
        check(any(uri.endswith(f"/{PREFIX}/oauth/callback") for uri in uris),
              f"oauth-client.json is answered from the template ({uris})")
    else:
        check(status == 404, f"oauth-client.json is refused for this origin (HTTP {status})")

    finish()


if __name__ == "__main__":
    main()
