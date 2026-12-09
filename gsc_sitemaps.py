#!/usr/bin/env python3
"""Submit invoicesnap.work sitemaps to Google Search Console (NIK-995, 9 Dec 2026).

Google ignores IndexNow. After production serves the new bytes and passes the live crawl,
publish.py calls submit_sitemaps() non-fatally to PUT sitemap.xml and sitemap-en.xml via
the Search Console v3 sitemaps.submit API using the Google service account key.

Usage:
  python3 gsc_sitemaps.py
  GSC_SA_KEY_PATH=/path/to/key.json python3 gsc_sitemaps.py
"""
from __future__ import annotations

import base64
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Sequence

SITE = "https://invoicesnap.work/"
FEEDS = (
    "https://invoicesnap.work/sitemap.xml",
    "https://invoicesnap.work/sitemap-en.xml",
)
SCOPE = "https://www.googleapis.com/auth/webmasters"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API_BASE = "https://www.googleapis.com/webmasters/v3/sites"
ENV_KEY_PATH = "GSC_SA_KEY_PATH"
TIMEOUT_SECONDS = 20


class GscSitemapError(Exception):
    def __init__(self, message: str, *, http_status: int | None = None) -> None:
        super().__init__(message)
        self.http_status = http_status


def resolve_key_path(key_path: Path | str | None = None) -> Path:
    if key_path is not None:
        return Path(key_path).expanduser()
    override = os.environ.get(ENV_KEY_PATH, "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".config" / "vault" / "master-vault-sa-key.json"


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def build_jwt_assertion(creds: dict[str, Any], *, now: int | None = None, scope: str = SCOPE) -> str:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding

    issued_at = int(time.time()) if now is None else int(now)
    token_uri = str(creds.get("token_uri") or TOKEN_URL)
    header = {"alg": "RS256", "typ": "JWT"}
    claims = {
        "iss": creds["client_email"],
        "scope": scope,
        "aud": token_uri,
        "iat": issued_at,
        "exp": issued_at + 3600,
    }
    unsigned = f"{_b64url(json.dumps(header, separators=(',', ':')).encode('utf-8'))}." \
               f"{_b64url(json.dumps(claims, separators=(',', ':')).encode('utf-8'))}"
    private_key = serialization.load_pem_private_key(
        str(creds["private_key"]).encode("utf-8"),
        password=None,
    )
    signature = private_key.sign(unsigned.encode("ascii"), padding.PKCS1v15(), hashes.SHA256())
    return f"{unsigned}.{_b64url(signature)}"


def _http_error_detail(err: urllib.error.HTTPError) -> str:
    try:
        return err.read()[:300].decode("utf-8", "replace").strip()
    except OSError:
        return ""


def fetch_access_token(
    creds: dict[str, Any],
    *,
    opener: Callable[..., Any] = urllib.request.urlopen,
    now: int | None = None,
    timeout: int = TIMEOUT_SECONDS,
) -> str:
    token_uri = str(creds.get("token_uri") or TOKEN_URL)
    assertion = build_jwt_assertion(creds, now=now)
    payload = urllib.parse.urlencode({
        "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
        "assertion": assertion,
    }).encode("utf-8")
    req = urllib.request.Request(
        token_uri,
        data=payload,
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    try:
        with opener(req, timeout=timeout) as resp:
            status = getattr(resp, "status", None) or resp.getcode()
            raw = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        detail = _http_error_detail(e)
        raise GscSitemapError(f"OAuth token HTTP {e.code}" + (f": {detail}" if detail else ""), http_status=e.code) from e
    except (urllib.error.URLError, OSError) as e:
        raise GscSitemapError(f"OAuth token request failed: {e}") from e
    try:
        body = json.loads(raw)
    except json.JSONDecodeError as e:
        raise GscSitemapError(f"OAuth token HTTP {status}: invalid JSON response") from e
    token = body.get("access_token")
    if status != 200 or not token:
        raise GscSitemapError(f"OAuth token HTTP {status}: missing access_token", http_status=status)
    return str(token)


def sitemap_endpoint(site: str, feed: str) -> str:
    return f"{API_BASE}/{urllib.parse.quote(site, safe='')}/sitemaps/{urllib.parse.quote(feed, safe='')}"


def submit_one(
    feed: str,
    token: str,
    *,
    site: str = SITE,
    opener: Callable[..., Any] = urllib.request.urlopen,
    timeout: int = TIMEOUT_SECONDS,
) -> dict[str, Any]:
    url = sitemap_endpoint(site, feed)
    put_req = urllib.request.Request(
        url,
        data=b"",
        method="PUT",
        headers={"Authorization": f"Bearer {token}", "Content-Length": "0"},
    )
    try:
        with opener(put_req, timeout=timeout) as resp:
            put_status = getattr(resp, "status", None) or resp.getcode()
            resp.read()
    except urllib.error.HTTPError as e:
        detail = _http_error_detail(e)
        raise GscSitemapError(f"HTTP {e.code}" + (f": {detail}" if detail else ""), http_status=e.code) from e
    except (urllib.error.URLError, OSError) as e:
        raise GscSitemapError(str(e)) from e

    if put_status not in (200, 204):
        raise GscSitemapError(f"unexpected HTTP {put_status}", http_status=put_status)

    info: dict[str, Any] = {}
    status_error = None
    get_req = urllib.request.Request(url, method="GET", headers={"Authorization": f"Bearer {token}"})
    try:
        with opener(get_req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            if raw.strip():
                info = json.loads(raw)
    except (urllib.error.HTTPError, urllib.error.URLError, OSError, json.JSONDecodeError) as e:
        status_error = str(e)

    return {
        "feed": feed,
        "ok": True,
        "http_status": put_status,
        "lastSubmitted": info.get("lastSubmitted"),
        "errors": info.get("errors"),
        "warnings": info.get("warnings"),
        "isPending": info.get("isPending"),
        "lastDownloaded": info.get("lastDownloaded"),
        **({"status_error": status_error} if status_error else {}),
    }


def submit_sitemaps(
    *,
    site: str = SITE,
    feeds: Sequence[str] = FEEDS,
    key_path: Path | str | None = None,
    opener: Callable[..., Any] = urllib.request.urlopen,
    log: Callable[[str], None] = print,
    timeout: int = TIMEOUT_SECONDS,
) -> dict[str, Any]:
    path = resolve_key_path(key_path)
    if not path.is_file():
        log(f"GSC sitemap submit skipped: service account key not found at {path}")
        return {"status": "skipped", "reason": "missing_key", "key_path": str(path), "results": []}

    try:
        creds = json.loads(path.read_text(encoding="utf-8"))
        if not creds.get("client_email") or not creds.get("private_key"):
            raise ValueError("missing client_email or private_key")
    except (OSError, json.JSONDecodeError, ValueError) as e:
        log(f"GSC sitemap submit warning: unreadable service account key at {path}: {e}")
        return {"status": "error", "reason": "invalid_key", "error": str(e), "results": []}

    try:
        token = fetch_access_token(creds, opener=opener, timeout=timeout)
    except Exception as e:
        log(f"GSC sitemap submit warning: {e}")
        return {"status": "error", "reason": "token_error", "error": str(e), "results": []}

    results: list[dict[str, Any]] = []
    any_error = False
    for feed in feeds:
        try:
            row = submit_one(feed, token, site=site, opener=opener, timeout=timeout)
            results.append(row)
            detail = f"lastSubmitted={row['lastSubmitted']}, errors={row['errors']}, warnings={row['warnings']}"
            if row.get("status_error"):
                detail += f" (status check warning: {row['status_error']})"
            log(f"GSC sitemap submitted: {feed} -> HTTP {row['http_status']} ({detail})")
        except GscSitemapError as e:
            any_error = True
            results.append({"feed": feed, "ok": False, "http_status": e.http_status, "error": str(e)})
            log(f"GSC sitemap warning: {feed} failed ({e})")

    return {"status": "error" if any_error else "ok", "site": site, "results": results}


def main() -> int:
    if len(sys.argv) > 1:
        print(__doc__)
        return 2
    res = submit_sitemaps()
    return 1 if res["status"] == "error" else 0


if __name__ == "__main__":
    sys.exit(main())
