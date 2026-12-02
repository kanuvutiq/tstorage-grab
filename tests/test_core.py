#!/usr/bin/env python3
"""Unit tests for tstorcore.py (no network needed)."""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir))
import tstorcore
import warcutil
from warcutil import WarcWriter

# A trimmed but structurally real /download page, exactly as tstorage.info
# (XFileSharing Pro) renders it after the file_code cookie is set -- see
# tstorcore.py's module docstring for where this was confirmed live.
FAKE_DOWNLOAD_PAGE = (
    '<html><body><div class="filepanel lft">'
    '<span class="dfilename">Stellar - Marionette (Motion).zip</span>'
    '<div class="upinfo">Uploaded on <b>2026-11-29</b> 15:21:15 by '
    '<a href="https://tstorage.info/users/zh25811">zh25811</a></div>'
    '</div>'
    '<div class="lft sec"><span class="statd">Downloaded</span>'
    '<span>62 times</span></div>'
    '<div class="lft sec"><span class="statd">size</span>'
    '<span>54.4 MB</span></div>'
    '<Table name="more_files">'
    '<TR><TD><a href="https://tstorage.info/e3jkcml22hyi">Other.zip</a>'
    '</TD><TD width="1%" nowrap align=right>37.7 Mb</TD></TR>'
    '</Table>'
    '</body></html>'
)

FAKE_NOT_FOUND_PAGE = '<html><body>Not Found<br>file was deleted</body></html>'

FAKE_USER_PAGE = (
    '<html><body>'
    '<a href="https://tstorage.info/245iwmsf5rms">File1.zip</a>'
    '<a href="https://tstorage.info/e3jkcml22hyi">File2.zip</a>'
    '</body></html>'
)


def test_parse_details():
    details = tstorcore.parse_details(FAKE_DOWNLOAD_PAGE)
    assert details["filename"] == "Stellar - Marionette (Motion).zip"
    assert details["uploader"] == "zh25811"
    assert details["uploaded_at"] == "2026-11-29 15:21:15"
    assert details["download_count"] == "62 times"
    assert details["size_display"] == "54.4 MB"
    print("test_core: parse_details reads filename/uploader/upload date/"
          "download count/size off the real XFileSharing download page")


def test_is_not_found():
    assert tstorcore.is_not_found(FAKE_NOT_FOUND_PAGE)
    assert not tstorcore.is_not_found(FAKE_DOWNLOAD_PAGE)
    print("test_core: is_not_found recognizes the literal 'Not Found'/"
          "'file was deleted' text a deleted/nonexistent code's page shows")


def test_extract_outlinks():
    outlinks = tstorcore.extract_outlinks(
        ["See https://example.com/ref and https://tstorage.info/abc123."])
    assert outlinks == ["https://example.com/ref"]
    print("test_core: extract_outlinks collects external links and "
          "excludes tstorage.info's own domain")


def test_extract_outlinks_survives_an_unparseable_url_shaped_string():
    """A real, confirmed live crash found on this warrior family's
    newsmth-grab sibling: some real free text produces a URL-shaped
    substring urlsplit() raises ValueError on ('Invalid IPv6 URL')
    instead of just finding no hostname -- this must never abort
    extraction of the other, real outlinks in the same text."""
    outlinks = tstorcore.extract_outlinks(
        ["bad http://example.com·[FROM: 1.2.3.4] but good https://real.example/x"])
    assert outlinks == ["https://real.example/x"]
    print("test_core: extract_outlinks skips a URL-shaped string urlsplit "
          "can't parse, instead of crashing the whole extraction")


def _fake_response(status, body, extra_headers=None):
    if isinstance(body, str):
        body = body.encode("utf-8")
    hdrs = {"__raw_head__": b"HTTP/1.1 %d X\r\n\r\n" % status,
           "__request_line__": "GET / HTTP/1.1",
           "__request_headers__": [("Host", "tstorage.info")],
           "__ip__": "127.0.0.1"}
    if extra_headers:
        hdrs.update(extra_headers)
    return status, body, hdrs


def test_archive_file_success():
    """The full four-step flow: GET /<code> (302 + Set-Cookie) -> GET
    /download (real info page) -> POST /download (302 to the tokenized
    direct-download URL) -> GET that URL (the actual bytes). Exercised
    against the exact request shapes confirmed live."""
    calls = []

    def fake_http_request(url, method="GET", data=None, headers=None,
                          cookies=None, **kw):
        calls.append((method, url.split("?")[0]))
        if url == "https://tstorage.info/245iwmsf5rms" and method == "GET":
            return _fake_response(
                302, b"", {"Set-Cookie": "file_code=245iwmsf5rms; path=/"})
        if url == "https://tstorage.info/download" and method == "GET":
            return _fake_response(200, FAKE_DOWNLOAD_PAGE)
        if url == "https://tstorage.info/download" and method == "POST":
            assert headers.get("Referer") == "https://tstorage.info/download"
            return _fake_response(
                302, b"",
                {"Location": "https://tstorage.info:183/d/TOKEN/file.zip"})
        if url == "https://tstorage.info:183/d/TOKEN/file.zip":
            return _fake_response(200, b"FAKEBYTES",
                                  {"Content-Type": "application/octet-stream"})
        raise AssertionError("unexpected request: %s %s" % (method, url))

    real = tstorcore.http_request
    tstorcore.http_request = fake_http_request
    tmp = tempfile.mkdtemp()
    try:
        rec = tstorcore.archive_file("245iwmsf5rms", tmp, warc=None, delay=0,
                                     log=lambda *_: None)
    finally:
        tstorcore.http_request = real

    assert rec["status"] == "archived"
    assert rec["details"]["filename"] == "Stellar - Marionette (Motion).zip"
    assert rec["download"] == {"ok": True}
    assert rec["bytes"] == len(b"FAKEBYTES")
    assert rec["related_files"] == ["e3jkcml22hyi"]
    assert os.path.exists(rec["file_path"])
    assert open(rec["file_path"], "rb").read() == b"FAKEBYTES"
    print("test_core: archive_file completes the real four-step XFileSharing "
          "flow and saves the actual bytes")


def test_archive_file_not_found():
    def fake_http_request(url, method="GET", data=None, headers=None,
                          cookies=None, **kw):
        if url == "https://tstorage.info/aaaaaaaaaaaa" and method == "GET":
            return _fake_response(
                302, b"", {"Set-Cookie": "file_code=aaaaaaaaaaaa; path=/"})
        if url == "https://tstorage.info/download":
            return _fake_response(200, FAKE_NOT_FOUND_PAGE)
        raise AssertionError("unexpected request: %s %s" % (method, url))

    real = tstorcore.http_request
    tstorcore.http_request = fake_http_request
    try:
        rec = tstorcore.archive_file("aaaaaaaaaaaa", tempfile.mkdtemp(),
                                     warc=None, delay=0, log=lambda *_: None)
    finally:
        tstorcore.http_request = real
    assert rec["status"] == "not_found"
    assert rec["download"] is None
    print("test_core: archive_file recognizes a deleted/nonexistent code "
          "via the real 'Not Found'/'file was deleted' page text")


def test_archive_file_captcha_not_attempted():
    """A CAPTCHA, if ever triggered, is flagged and NOT solved -- same
    never-bypass-an-access-control rule as this project's siblings."""
    def fake_http_request(url, method="GET", data=None, headers=None,
                          cookies=None, **kw):
        if url == "https://tstorage.info/245iwmsf5rms" and method == "GET":
            return _fake_response(
                302, b"", {"Set-Cookie": "file_code=245iwmsf5rms; path=/"})
        if url == "https://tstorage.info/download" and method == "GET":
            return _fake_response(200, FAKE_DOWNLOAD_PAGE)
        if url == "https://tstorage.info/download" and method == "POST":
            return _fake_response(200, "<div>Please solve the captcha</div>")
        raise AssertionError("unexpected request: %s %s" % (method, url))

    real = tstorcore.http_request
    tstorcore.http_request = fake_http_request
    try:
        rec = tstorcore.archive_file("245iwmsf5rms", tempfile.mkdtemp(),
                                     warc=None, delay=0, log=lambda *_: None)
    finally:
        tstorcore.http_request = real
    assert rec["download"] == {"ok": False, "reason": "captcha"}
    print("test_core: archive_file flags a captcha without attempting to "
          "solve it")


def test_archive_profile_success():
    def fake_http_request(url, method="GET", data=None, headers=None,
                          cookies=None, **kw):
        if url == "https://tstorage.info/users/zh25811":
            return _fake_response(200, FAKE_USER_PAGE)
        raise AssertionError("unexpected request: %s %s" % (method, url))

    real = tstorcore.http_request
    tstorcore.http_request = fake_http_request
    try:
        rec = tstorcore.archive_profile("zh25811", tempfile.mkdtemp(),
                                        warc=None, delay=0, log=lambda *_: None)
    finally:
        tstorcore.http_request = real
    assert rec["status"] == "archived"
    assert rec["files_listed"] == ["245iwmsf5rms", "e3jkcml22hyi"]
    print("test_core: archive_profile lists an uploader's public files")


def test_archive_profile_not_found():
    def fake_http_request(url, method="GET", data=None, headers=None,
                          cookies=None, **kw):
        return _fake_response(200, FAKE_NOT_FOUND_PAGE)

    real = tstorcore.http_request
    tstorcore.http_request = fake_http_request
    try:
        rec = tstorcore.archive_profile("nosuchuser", tempfile.mkdtemp(),
                                        warc=None, delay=0, log=lambda *_: None)
    finally:
        tstorcore.http_request = real
    assert rec["status"] == "not_found"
    print("test_core: archive_profile recognizes a deleted/nonexistent user")


def test_archive_file_fetches_uploader_profile_once_per_batch():
    """A real gap this project's own tstorage_items.py docstring named as a
    'future enhancement': the catalogue listing that discovers files never
    exposes an uploader's username, so a username is only ever learned
    from a file's own page. archive_file() now fetches that uploader's
    profile the first time it's seen in a batch (seen_users), sourced
    straight from the file page, and reuses the cached record for a
    second file by the same uploader instead of refetching their page."""
    user_calls = []

    def fake_http_request(url, method="GET", data=None, headers=None,
                          cookies=None, **kw):
        if url in ("https://tstorage.info/245iwmsf5rms",
                   "https://tstorage.info/codetwo0000") and method == "GET":
            code = url.rsplit("/", 1)[-1]
            return _fake_response(
                302, b"", {"Set-Cookie": "file_code=%s; path=/" % code})
        if url == "https://tstorage.info/download" and method == "GET":
            return _fake_response(200, FAKE_DOWNLOAD_PAGE)
        if url == "https://tstorage.info/download" and method == "POST":
            return _fake_response(
                302, b"",
                {"Location": "https://tstorage.info:183/d/TOKEN/file.zip"})
        if url == "https://tstorage.info:183/d/TOKEN/file.zip":
            return _fake_response(200, b"X",
                                  {"Content-Type": "application/octet-stream"})
        if url == "https://tstorage.info/users/zh25811":
            user_calls.append(url)
            return _fake_response(200, FAKE_USER_PAGE)
        raise AssertionError("unexpected request: %s %s" % (method, url))

    real = tstorcore.http_request
    tstorcore.http_request = fake_http_request
    tmp = tempfile.mkdtemp()
    seen_users = {}
    try:
        rec1 = tstorcore.archive_file("245iwmsf5rms", tmp, warc=None, delay=0,
                                      log=lambda *_: None, seen_users=seen_users)
        rec2 = tstorcore.archive_file("codetwo0000", tmp, warc=None, delay=0,
                                      log=lambda *_: None, seen_users=seen_users)
    finally:
        tstorcore.http_request = real

    assert len(user_calls) == 1
    assert rec1["uploader_profile"]["status"] == "archived"
    assert rec2["uploader_profile"] is rec1["uploader_profile"]
    assert set(seen_users.keys()) == {"zh25811"}
    print("test_core: archive_file fetches a newly-seen uploader's profile, "
          "sourced from the file page, and reuses the cached record for a "
          "later file by the same uploader in one batch")


def test_archive_file_without_seen_users_does_not_fetch_a_profile():
    """Default behavior (seen_users=None, as every existing caller/test in
    this file already relies on) stays exactly as before: no profile
    fetch at all, so passing seen_users must be opt-in, not a surprise."""
    def fake_http_request(url, method="GET", data=None, headers=None,
                          cookies=None, **kw):
        if url == "https://tstorage.info/245iwmsf5rms" and method == "GET":
            return _fake_response(
                302, b"", {"Set-Cookie": "file_code=245iwmsf5rms; path=/"})
        if url == "https://tstorage.info/download" and method == "GET":
            return _fake_response(200, FAKE_DOWNLOAD_PAGE)
        if url == "https://tstorage.info/download" and method == "POST":
            return _fake_response(
                302, b"",
                {"Location": "https://tstorage.info:183/d/TOKEN/file.zip"})
        if url == "https://tstorage.info:183/d/TOKEN/file.zip":
            return _fake_response(200, b"X",
                                  {"Content-Type": "application/octet-stream"})
        raise AssertionError("unexpected request: %s %s" % (method, url))

    real = tstorcore.http_request
    tstorcore.http_request = fake_http_request
    try:
        rec = tstorcore.archive_file("245iwmsf5rms", tempfile.mkdtemp(),
                                     warc=None, delay=0, log=lambda *_: None)
    finally:
        tstorcore.http_request = real
    assert rec["uploader_profile"] is None
    print("test_core: archive_file fetches no profile at all when the "
          "caller doesn't pass seen_users, matching every pre-existing "
          "caller's behavior")


def test_warc_output_shape():
    """Independent of the mocked-request tests above: a real WarcWriter
    actually receives well-formed response/request pairs for the four-step
    flow."""
    def fake_http_request(url, method="GET", data=None, headers=None,
                          cookies=None, **kw):
        if url == "https://tstorage.info/245iwmsf5rms" and method == "GET":
            return _fake_response(
                302, b"", {"Set-Cookie": "file_code=245iwmsf5rms; path=/"})
        if url == "https://tstorage.info/download" and method == "GET":
            return _fake_response(200, FAKE_DOWNLOAD_PAGE)
        if url == "https://tstorage.info/download" and method == "POST":
            return _fake_response(
                302, b"",
                {"Location": "https://tstorage.info:183/d/TOKEN/file.zip"})
        if url == "https://tstorage.info:183/d/TOKEN/file.zip":
            return _fake_response(200, b"FAKEBYTES")
        raise AssertionError("unexpected request: %s %s" % (method, url))

    real = tstorcore.http_request
    tstorcore.http_request = fake_http_request
    tmp = tempfile.mkdtemp()
    warc_path = os.path.join(tmp, "test.warc.gz")
    warc = WarcWriter(warc_path, compress="gzip")
    try:
        tstorcore.archive_file("245iwmsf5rms", tmp, warc=warc, delay=0,
                               log=lambda *_: None)
    finally:
        tstorcore.http_request = real
        warc.close()

    import re as _re
    records = list(warcutil.read_records(warc_path))
    types = [_re.search(r"WARC-Type:\s*(\S+)", r[0]).group(1)
            for r in records]
    assert types == (["warcinfo"] + ["response", "request"] * 4), types
    print("test_core: archive_file's four real HTTP transactions are "
          "written as proper WARC response/request pairs")


def main():
    test_parse_details()
    test_is_not_found()
    test_extract_outlinks()
    test_extract_outlinks_survives_an_unparseable_url_shaped_string()
    test_archive_file_success()
    test_archive_file_not_found()
    test_archive_file_captcha_not_attempted()
    test_archive_profile_success()
    test_archive_profile_not_found()
    test_archive_file_fetches_uploader_profile_once_per_batch()
    test_archive_file_without_seen_users_does_not_fetch_a_profile()
    test_warc_output_shape()
    print("test_core: all assertions passed")


if __name__ == "__main__":
    main()
