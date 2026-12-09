#!/usr/bin/env python3
"""Unit tests for gsc_sitemaps.py and publish.notify_gsc_sitemaps (NIK-995, 9 Dec 2026).

Uses mocked HTTP responses and an ephemeral RSA keypair in a temporary directory:
zero live network calls and zero reads of ~/.config/vault/master-vault-sa-key.json.
"""
from __future__ import annotations

import base64
import io
import json
import os
import sys
import tempfile
import urllib.error
import urllib.parse
from pathlib import Path
from unittest import mock

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import gsc_sitemaps  # noqa: E402
import publish  # noqa: E402


class FakeResponse:
    def __init__(self, status: int, body: bytes = b"") -> None:
        self.status = status
        self._body = body

    def getcode(self) -> int:
        return self.status

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *args) -> None:
        return None


def _make_key_file(directory: Path) -> tuple[Path, rsa.RSAPublicKey]:
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    key_path = directory / "sa-key.json"
    key_path.write_text(json.dumps({
        "type": "service_account",
        "client_email": "gsc-test@example.iam.gserviceaccount.com",
        "private_key": pem,
        "token_uri": "https://oauth2.googleapis.com/token",
    }), encoding="utf-8")
    return key_path, private.public_key()


def _b64url_decode(part: str) -> bytes:
    pad = "=" * ((4 - len(part) % 4) % 4)
    return base64.urlsafe_b64decode(part + pad)


def test_submit_sitemaps_success_204_and_200() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        key_path, pubkey = _make_key_file(Path(tmp))
        seen: list[tuple[str, str, dict[str, str]]] = []
        put_statuses = iter([204, 200])

        def fake_urlopen(req, timeout=20):
            method = req.get_method()
            url = req.full_url
            headers = {k.lower(): v for k, v in req.header_items()}
            seen.append((method, url, headers))
            if url == "https://oauth2.googleapis.com/token":
                form = urllib.parse.parse_qs(req.data.decode("utf-8"))
                assert form["grant_type"] == ["urn:ietf:params:oauth:grant-type:jwt-bearer"]
                assertion = form["assertion"][0]
                h_b64, c_b64, s_b64 = assertion.split(".")
                header = json.loads(_b64url_decode(h_b64))
                claims = json.loads(_b64url_decode(c_b64))
                assert header == {"alg": "RS256", "typ": "JWT"}
                assert claims["iss"] == "gsc-test@example.iam.gserviceaccount.com"
                assert claims["scope"] == "https://www.googleapis.com/auth/webmasters"
                assert claims["aud"] == "https://oauth2.googleapis.com/token"
                assert claims["exp"] - claims["iat"] == 3600
                pubkey.verify(
                    _b64url_decode(s_b64),
                    f"{h_b64}.{c_b64}".encode("ascii"),
                    padding.PKCS1v15(),
                    hashes.SHA256(),
                )
                return FakeResponse(200, json.dumps({"access_token": "tok-123"}).encode("utf-8"))
            assert headers.get("authorization") == "Bearer tok-123"
            if method == "PUT":
                return FakeResponse(next(put_statuses), b"")
            if method == "GET":
                return FakeResponse(200, json.dumps({
                    "lastSubmitted": "2026-12-09T09:00:00.000Z",
                    "errors": "0",
                    "warnings": "0",
                    "isPending": False,
                }).encode("utf-8"))
            raise AssertionError(f"unexpected request {method} {url}")

        logs: list[str] = []
        res = gsc_sitemaps.submit_sitemaps(key_path=key_path, opener=fake_urlopen, log=logs.append)
        assert res["status"] == "ok", res
        assert [r["http_status"] for r in res["results"]] == [204, 200]
        assert [r["feed"] for r in res["results"]] == list(gsc_sitemaps.FEEDS)
        assert all(r["lastSubmitted"] == "2026-12-09T09:00:00.000Z" for r in res["results"])
        assert all(r["errors"] == "0" and r["warnings"] == "0" for r in res["results"])

        expected_put_urls = [
            "https://www.googleapis.com/webmasters/v3/sites/https%3A%2F%2Finvoicesnap.work%2F/sitemaps/https%3A%2F%2Finvoicesnap.work%2Fsitemap.xml",
            "https://www.googleapis.com/webmasters/v3/sites/https%3A%2F%2Finvoicesnap.work%2F/sitemaps/https%3A%2F%2Finvoicesnap.work%2Fsitemap-en.xml",
        ]
        put_urls = [u for m, u, _ in seen if m == "PUT"]
        assert put_urls == expected_put_urls
        assert len(logs) == 2
        assert "HTTP 204" in logs[0] and "lastSubmitted=2026-12-09T09:00:00.000Z" in logs[0] and "errors=0" in logs[0] and "warnings=0" in logs[0]
        assert "HTTP 200" in logs[1] and "sitemap-en.xml" in logs[1]


def test_submit_sitemaps_http_error_graceful() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        key_path, _ = _make_key_file(Path(tmp))

        def fake_urlopen(req, timeout=20):
            if req.full_url == "https://oauth2.googleapis.com/token":
                return FakeResponse(200, json.dumps({"access_token": "tok-err"}).encode("utf-8"))
            if req.get_method() == "PUT" and "sitemap-en.xml" in req.full_url:
                raise urllib.error.HTTPError(
                    req.full_url, 403, "Forbidden", hdrs=None, fp=io.BytesIO(b'{"error":"forbidden"}')
                )
            if req.get_method() == "PUT":
                return FakeResponse(204, b"")
            return FakeResponse(200, json.dumps({"lastSubmitted": "2026-12-09T09:01:00Z", "errors": "0", "warnings": "1"}).encode("utf-8"))

        logs: list[str] = []
        res = gsc_sitemaps.submit_sitemaps(key_path=key_path, opener=fake_urlopen, log=logs.append)
        assert res["status"] == "error"
        assert res["results"][0]["ok"] is True and res["results"][0]["http_status"] == 204
        assert res["results"][1]["ok"] is False and res["results"][1]["http_status"] == 403
        assert any("403" in line and "sitemap-en.xml" in line for line in logs)

        # Token HTTP error is also handled gracefully without throwing.
        def failing_token(req, timeout=20):
            raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", hdrs=None, fp=io.BytesIO(b"bad_jwt"))

        token_logs: list[str] = []
        tok_res = gsc_sitemaps.submit_sitemaps(key_path=key_path, opener=failing_token, log=token_logs.append)
        assert tok_res["status"] == "error" and tok_res["reason"] == "token_error"
        assert any("401" in line for line in token_logs)


def test_submit_sitemaps_missing_key_graceful_skip() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        missing = Path(tmp) / "does-not-exist.json"
        called = False

        def fail_if_called(*args, **kwargs):
            nonlocal called
            called = True
            raise AssertionError("network must not be called when key file is absent")

        logs: list[str] = []
        with mock.patch.dict(os.environ, {gsc_sitemaps.ENV_KEY_PATH: str(missing)}):
            res = gsc_sitemaps.submit_sitemaps(opener=fail_if_called, log=logs.append)
        assert not called
        assert res["status"] == "skipped" and res["reason"] == "missing_key"
        assert any("skipped" in line and str(missing) in line for line in logs)


def test_publish_notify_gsc_sitemaps_is_non_fatal() -> None:
    stderr = io.StringIO()
    with mock.patch("gsc_sitemaps.submit_sitemaps", return_value={"status": "error", "results": []}), \
         mock.patch("sys.stderr", stderr):
        publish.notify_gsc_sitemaps()
    assert "publish stays live" in stderr.getvalue()

    stderr2 = io.StringIO()
    with mock.patch("gsc_sitemaps.submit_sitemaps", side_effect=RuntimeError("boom")), \
         mock.patch("sys.stderr", stderr2):
        publish.notify_gsc_sitemaps()
    assert "boom" in stderr2.getvalue() and "publish stays live" in stderr2.getvalue()


def main() -> int:
    test_submit_sitemaps_success_204_and_200()
    test_submit_sitemaps_http_error_graceful()
    test_submit_sitemaps_missing_key_graceful_skip()
    test_publish_notify_gsc_sitemaps_is_non_fatal()
    print("PASS test_gsc_sitemaps: 4/4 tests (204/200 success, HTTP errors, missing-key skip, publish non-fatal)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
