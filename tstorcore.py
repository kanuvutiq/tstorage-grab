"""tstorcore.py - archives one tstorage.info file (metadata + bytes) or one
uploader's profile page.

tstorage.info runs XFileSharing Pro (Sibsoft Ltd) -- the same commercial
file-host script that powers many similar "premium file host" sites. Traced
live, not guessed:

  GET  /<code>                     sets a `file_code` cookie, 302s to /download
  GET  /download                   (with that cookie) the file's info page:
                                    filename, uploader, upload date, size,
                                    download count -- all in plain HTML, no
                                    JS rendering involved
  POST /download                   op=download2&id=<code>&rand=&referer=&
                                    method_free=&method_premium=, with a
                                    Referer header (required -- omitting it
                                    gets a silent empty 200, not an error) ->
                                    302 to a time-limited, tokenized direct
                                    download URL on a different port (observed:
                                    :183) that serves the actual bytes. No
                                    CAPTCHA or wait was ever triggered in
                                    testing (a handful of files, 9 KB-106 MB);
                                    this project still detects and flags one
                                    if it ever appears (never attempted to
                                    solve one -- see attempt_download).
  GET  /users/<username>           a thin profile page: just a list of that
                                    uploader's public files (capped, no
                                    pagination, no bio/avatar) -- most of its
                                    value is already covered by the catalogue
                                    walk that discovers files in the first
                                    place; archived anyway since it is still
                                    public site content. The catalogue
                                    listing never exposes a username per row
                                    (confirmed live), so this project has no
                                    way to seed `/users/<username>` directly;
                                    instead archive_file() learns a username
                                    from each file's own page and fetches
                                    their profile the first time it sees
                                    them in a batch -- see `seen_users`.

There is no sequential file-id space to walk (codes are opaque, effectively
random 12-character strings) -- `/catalogue/?op=catalogue&per_page=30&page=N`
is the real, complete, paginated listing of every file an uploader has
chosen to make public (confirmed: "(32068 total)" page-count footer, sorted
newest-first by default, so page 1 is the live upload frontier). This is
the discovery mechanism `tstorage-items` (the seeder) uses instead of an id
walk; see that repo. A file NOT set to public by its uploader is invisible
to this project entirely -- there is no way to enumerate or access it
without the uploader's own link, which this project does not have and does
not go looking for.

A deleted or never-existed code lands on the same /download page, with the
literal text "Not Found" / "file was deleted" instead of file details --
confirmed live against both a deliberately-invalid code and a real deleted
one.

No robots.txt exists on this site at all (confirmed: the path falls through
to the ordinary homepage, not a 404 or a real robots file) -- so there is
nothing to even consider disregarding.
"""
import html
import json
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request

import warcutil

BASE = "https://tstorage.info"
UA = "Mozilla/5.0 (X11; Linux i686; rv:124.0) Gecko/20100101 Firefox/124.0"

# tstorage.info's server sends only its leaf certificate (*.tstorage.info),
# never the GlobalSign intermediate that issued it -- confirmed independently
# with `openssl s_client -connect tstorage.info:443`: "Certificate chain"
# lists exactly one entry, and verification fails with "unable to get local
# issuer certificate" against the real system trust store, not just this
# project's. This is a genuine server misconfiguration (RFC 8446 doesn't
# require serving the full chain, but every browser and every well-behaved
# server does), not something to quietly route around with verify=False:
# mainstream browsers still connect fine ONLY because they do AIA chasing
# (fetching a missing intermediate from the cert's own Authority Information
# Access URL and caching it) -- something Python's ssl/urllib do not do
# automatically. This is that same intermediate, fetched the same way a
# browser would (via the leaf cert's own AIA URL,
# http://secure.globalsign.com/cacert/gsgccr6alphasslca2025.crt) and pinned
# here so every run gets full, real chain verification without an extra
# request. Valid until 2027-05-21 (encoded in the cert itself); if it's
# rotated before this project is next touched, re-fetch with:
#   openssl s_client -connect tstorage.info:443 -servername tstorage.info \
#     2>/dev/null | openssl x509 -noout -text | grep -A2 "CA Issuers"
# then `curl <that URL> | openssl x509 -inform DER` for the new PEM.
_TSTORAGE_MISSING_INTERMEDIATE = """-----BEGIN CERTIFICATE-----
MIIFjTCCA3WgAwIBAgIRAIN9TriekS/nLK07x2kt3CAwDQYJKoZIhvcNAQELBQAw
TDEgMB4GA1UECxMXR2xvYmFsU2lnbiBSb290IENBIC0gUjYxEzARBgNVBAoTCkds
b2JhbFNpZ24xEzARBgNVBAMTCkdsb2JhbFNpZ24wHhcNMjUwNTIxMDIzNjUyWhcN
MjcwNTIxMDAwMDAwWjBVMQswCQYDVQQGEwJCRTEZMBcGA1UEChMQR2xvYmFsU2ln
biBudi1zYTErMCkGA1UEAxMiR2xvYmFsU2lnbiBHQ0MgUjYgQWxwaGFTU0wgQ0Eg
MjAyNTCCASIwDQYJKoZIhvcNAQEBBQADggEPADCCAQoCggEBAJ/oiu0Bviq52UUE
ADbFWmgu3rC7KDSMoorLN1Wd03McG3Z1aP71DlPCE33838r72Dfuj5M9LXfiQLJp
Au6MwNExmKOzothw4x0zGf5oBYyrCMGm3fBpLPafwYQ3MchBOWMTbf83rKUPLH48
KCJ0MnU8GUl8oA/J81wIvbbKPuNrFf6hvJDccjzc4NyxLz3A89zjV2g5whCg5O0u
9YX4Zxk9JHuc/LvllOJO4waAYLjbWBJkz3rV3ts1SmSYnJqmyRTIjXwQgRvhEYqt
DbRskt0W7M6cPwCze3GTBN2UHNpHkMs3YmVxku68I0aOQn5+uz//fDROP3z1Z/7I
APteRtECAwEAAaOCAV8wggFbMA4GA1UdDwEB/wQEAwIBhjAdBgNVHSUEFjAUBggr
BgEFBQcDAQYIKwYBBQUHAwIwEgYDVR0TAQH/BAgwBgEB/wIBADAdBgNVHQ4EFgQU
xbSTj28r3B5Iv7cQMIXO0bK7SC0wHwYDVR0jBBgwFoAUrmwFo5MT4qLn4tcc1sfw
f8hnU6AwewYIKwYBBQUHAQEEbzBtMC4GCCsGAQUFBzABhiJodHRwOi8vb2NzcDIu
Z2xvYmFsc2lnbi5jb20vcm9vdHI2MDsGCCsGAQUFBzAChi9odHRwOi8vc2VjdXJl
Lmdsb2JhbHNpZ24uY29tL2NhY2VydC9yb290LXI2LmNydDA2BgNVHR8ELzAtMCug
KaAnhiVodHRwOi8vY3JsLmdsb2JhbHNpZ24uY29tL3Jvb3QtcjYuY3JsMCEGA1Ud
IAQaMBgwCAYGZ4EMAQIBMAwGCisGAQQBoDIKAQMwDQYJKoZIhvcNAQELBQADggIB
AB/uvBuZf4CiuSahwiXn4geF52roAH+6jxsEPTXTfb7bbeMDXsYgRRsOTNA70ruZ
Tnz5DfFMuBhNoFhIFb0qR1izdy6VkdKOqFPNF2dOFI1EcnY9l2ory9mrzHqVbrL4
vzUd17FLUVyjTVU7PAv4nxyhnO1GTeT83YlrdRF31NyR6bvZVTEERHmpbWSgeveJ
LRtaMzlGWiLZ8IwkH7o6GH3jp/KPtDW4Npu8w64HrRZdN2pqQhi7+YKwfHM7H+2U
dM1BGN0sjOWMVbMSB9MtCsleS2Mb7TRZEbOHxECJLLIluQypZr7Pol3+hAqrhyKI
k+6y+Da0NeDuWxW59Ku4NvClqW1UFX1SpfNGhzVfp/CH+vPM1tySomx2jE0EnYZu
GwVucXPBsp5nUWqUV9+143glVuS7GTg9hFPjNBInn17HbCoIIQIOzj5Vd9bK3A9U
GxXNpwenDHEalCsD/4eQYDHPhFE7sNe0D/OXu+FAM02VZkARx37Jp4bDdujvgL9P
vZPR3wThvDN1CTU8Bc3xea3yKFAraKcPZLkhReQUAm2VpR+HSJRPlUpYizlF9WkL
h3KcAVCBJWvnOkVwxyU5QJMcnwW95JlOtx+9100GL99jHE5rs3gXp7F4bg8H01QT
9jVOhBBmQ7nQoXuwI0tqal2QUqZz3eeu62CU7xBwtfYR
-----END CERTIFICATE-----"""


def _build_ssl_context():
    ctx = ssl.create_default_context()
    ctx.load_verify_locations(cadata=_TSTORAGE_MISSING_INTERMEDIATE)
    return ctx


_SSL_CONTEXT = _build_ssl_context()

FILENAME_RE = re.compile(r'<span class="dfilename">([^<]*)</span>')
UPLOADER_RE = re.compile(r'<a href="https://tstorage\.info/users/([^"]+)"')
UPLOAD_DATE_RE = re.compile(
    r'Uploaded on\s*<b>([^<]*)</b>\s*([0-9:]*)', re.S)
DOWNLOADS_RE = re.compile(
    r'<span class="statd">Downloaded</span>\s*<span>([^<]*)</span>', re.S)
SIZE_RE = re.compile(r'<span class="statd">size</span>\s*<span>([^<]*)</span>',
                     re.S)
NOT_FOUND_RE = re.compile(r'Not Found|file was deleted', re.IGNORECASE)
CAPTCHA_RE = re.compile(r'captcha|recaptcha', re.IGNORECASE)
MORE_FILES_RE = re.compile(
    r'<a href="https://tstorage\.info/([a-zA-Z0-9]{8,16})">([^<]*)</a>'
    r'</TD><TD[^>]*>([^<]*)</TD>')

_INTERNAL_DOMAINS = ("tstorage.info",)
_OUTLINK_RE = re.compile(r'https?://[^\s<>"\')\]]+')


def extract_outlinks(texts):
    """Same convention as this project's bowlroll.net/deviantart.com
    siblings: external links found in whatever free text a page exposes --
    candidates for ArchiveTeam's URLs project (tracker `urls`; NOT the
    unrelated URLTeam project, which only archives URL-shortener mappings).
    Collected only; getting them INTO that project automatically needs a
    project-specific backfeed key this project doesn't have -- see
    warcutil.submit_backfeed's docstring and pipeline.py's
    TS_URLS_BACKFEED_KEY."""
    seen, out = set(), []
    for text in texts:
        if not text:
            continue
        for url in _OUTLINK_RE.findall(text):
            url = url.rstrip(").,;:!?’'\"")
            # A real, confirmed live crash found while adding this same
            # extract_outlinks convention to this warrior family's
            # newsmth-grab sibling: some real free text produces a
            # URL-shaped substring urlsplit() raises ValueError on
            # ("Invalid IPv6 URL") rather than just finding no hostname --
            # confirmed there to be universal, not a one-off (every single
            # real post on that site triggered it). Never let failing to
            # extract one outlink abort the whole archive.
            try:
                host = (urllib.parse.urlsplit(url).hostname or "").lower()
            except ValueError:
                continue
            if not host or any(host == d or host.endswith("." + d)
                              for d in _INTERNAL_DOMAINS):
                continue
            if url not in seen:
                seen.add(url)
                out.append(url)
    return out


def write_outlinks_sidecar(page_url, outlinks, out_dir, name_prefix, warc):
    if not outlinks:
        return
    import os
    path = os.path.join(out_dir, name_prefix + ".outlinks.txt")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(outlinks) + "\n")
    if warc:
        body = ("\n".join(outlinks) + "\n").encode("utf-8")
        warc.write_record("resource", page_url + "#outlinks.txt", body,
                          "text/plain")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Stops urllib from auto-following 301/302/303/307. The XFileSharing
    cookie-then-redirect flow needs the Location header and Set-Cookie from
    the redirect response itself (fetch_file_page reads both explicitly and
    issues the next request itself) -- and a plain urlopen's automatic
    redirect-following drops Set-Cookie on the floor entirely anyway, since
    it isn't cookie-jar-aware, so auto-following would silently lose the
    one piece of state this flow depends on."""
    def redirect_request(self, *a, **kw):
        return None


_OPENER = urllib.request.build_opener(
    _NoRedirect, urllib.request.HTTPSHandler(context=_SSL_CONTEXT))


def http_request(url, method="GET", data=None, headers=None, cookies=None,
                 retries=4, timeout=60, backoff=3.0):
    """Returns (status, body_bytes, headers_dict). Never raises on a plain
    HTTP error/redirect status -- those are meaningful outcomes here, not
    failures -- only on a genuine network failure after retries. Same
    WARC-provenance capture as this project's bowlroll.net/deviantart.com
    siblings (`__raw_head__`/`__request_line__`/`__request_headers__`/
    `__ip__`), minus `__final_url__` (meaningless here since redirects are
    never auto-followed -- see _NoRedirect)."""
    hdrs = {"User-Agent": UA}
    if headers:
        hdrs.update(headers)
    if cookies:
        hdrs["Cookie"] = "; ".join("%s=%s" % (k, v) for k, v in cookies.items())

    parsed = urllib.parse.urlsplit(url)
    path = parsed.path or "/"
    if parsed.query:
        path += "?" + parsed.query
    request_line = "%s %s HTTP/1.1" % (method, path)
    request_headers = ([("Host", parsed.netloc)] + list(hdrs.items())
                       + [("Accept-Encoding", "identity"), ("Connection", "close")])
    recorded_request_headers = list(request_headers)   # Cookie recorded as sent

    last_exc = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(
                url, data=data, headers=hdrs, method=method)
            try:
                resp = _OPENER.open(req, timeout=timeout)
            except urllib.error.HTTPError as exc:
                resp = exc
            with resp:
                body = resp.read()
                status = resp.code if hasattr(resp, "code") else resp.status
                hd = dict(resp.headers)
                reason = getattr(resp, "reason", "") or ""
                lines = ["HTTP/1.1 %s %s" % (status, reason)]
                for k, v in resp.headers.items():
                    lines.append("%s: %s" % (k, v))
                hd["__raw_head__"] = ("\r\n".join(lines) + "\r\n\r\n").encode(
                    "utf-8", "replace")
                hd["__request_line__"] = request_line
                hd["__request_headers__"] = recorded_request_headers
                try:
                    hd["__ip__"] = resp.fp.raw._sock.getpeername()[0]
                except Exception:
                    hd["__ip__"] = None
                return status, body, hd
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_exc = exc
            if attempt + 1 < retries:
                time.sleep(backoff * (attempt + 1))
    raise last_exc


def _record(warc, rtype, url, body, hdrs, ctype):
    if warc is None:
        return None
    return warc.write_record(rtype, url, body, ctype,
                             http_head=hdrs.get("__raw_head__"),
                             ip=hdrs.get("__ip__"),
                             request_line=hdrs.get("__request_line__"),
                             request_headers=hdrs.get("__request_headers__"))


def parse_details(html_text):
    out = {}
    m = FILENAME_RE.search(html_text)
    if m:
        out["filename"] = html.unescape(m.group(1).strip())
    m = UPLOADER_RE.search(html_text)
    if m:
        out["uploader"] = m.group(1)
    m = UPLOAD_DATE_RE.search(html_text)
    if m:
        out["uploaded_at"] = (m.group(1) + " " + m.group(2)).strip()
    m = DOWNLOADS_RE.search(html_text)
    if m:
        out["download_count"] = m.group(1).strip()
    m = SIZE_RE.search(html_text)
    if m:
        out["size_display"] = m.group(1).strip()
    return out


def is_not_found(html_text):
    return bool(NOT_FOUND_RE.search(html_text))


def fetch_file_page(code, log=print):
    """Step 1+2 of the XFileSharing flow: GET /<code> to mint the
    `file_code` cookie, then GET /download with it to get the real info
    page. Returns (status, html_text, hdrs_of_the_download_page,
    initial_hdrs) or (None, None, None, None) if the first hop didn't
    behave as expected."""
    url1 = "%s/%s" % (BASE, code)
    status1, body1, hdrs1 = http_request(url1, cookies=None)
    if status1 not in (301, 302):
        # tstorage always 302s a valid-shaped code to /download; anything
        # else (e.g. a 200 with real page content) means the site's own
        # routing changed, not something to guess around.
        return status1, body1.decode("utf-8", "replace"), hdrs1, hdrs1
    cookie_header = hdrs1.get("Set-Cookie", "")
    m = re.search(r'file_code=([^;]+)', cookie_header)
    cookies = {"file_code": m.group(1)} if m else {"file_code": code}
    url2 = "%s/download" % BASE
    status2, body2, hdrs2 = http_request(url2, cookies=cookies)
    return status2, body2.decode("utf-8", "replace"), hdrs2, hdrs1


def attempt_download(code, out_dir, rec, warc, log):
    """Step 3+4: POST the download2 form (Referer required), follow the
    302 to the tokenized direct-download URL, fetch the bytes. Never
    attempts to solve a CAPTCHA if one appears -- flags it and stops,
    exactly like this project's siblings never guess a password or bypass
    a permission gate."""
    url = "%s/download" % BASE
    cookies = {"file_code": code}
    data = urllib.parse.urlencode({
        "op": "download2", "id": code, "rand": "", "referer": "",
        "method_free": "", "method_premium": "",
    }).encode("utf-8")
    status, body, hdrs = http_request(
        url, method="POST", data=data, cookies=cookies,
        headers={"Referer": url,
                "Content-Type": "application/x-www-form-urlencoded"})
    _record(warc, "response", url, body, hdrs, "text/html")
    text = body.decode("utf-8", "replace") if body else ""
    if CAPTCHA_RE.search(text):
        rec["download"] = {"ok": False, "reason": "captcha"}
        log("  captcha encountered; not attempting to solve it")
        return
    location = hdrs.get("Location")
    if status not in (301, 302) or not location:
        rec["download"] = {"ok": False,
                           "reason": "no_download_link (status=%s)" % status}
        return
    # The direct-download Location header comes back with raw spaces/
    # parentheses in the filename portion of the path, not percent-encoded
    # -- real browsers tolerate this (they re-encode before sending), but
    # Python's http.client rejects it outright as a control-character URL.
    parsed_loc = urllib.parse.urlsplit(location)
    safe_path = urllib.parse.quote(parsed_loc.path, safe="/%")
    location = urllib.parse.urlunsplit(
        (parsed_loc.scheme, parsed_loc.netloc, safe_path,
        parsed_loc.query, parsed_loc.fragment))
    dl_status, dl_body, dl_hdrs = http_request(location)
    ctype = dl_hdrs.get("Content-Type", "application/octet-stream")
    _record(warc, "response", location, dl_body, dl_hdrs, ctype)
    if dl_status != 200:
        rec["download"] = {"ok": False, "reason": "http_%d" % dl_status}
        return
    import os
    fname = rec.get("details", {}).get("filename") or code
    safe_name = re.sub(r'[^\w.\- ]', "_", fname)[:150]
    path = os.path.join(out_dir, "%s_%s" % (code, safe_name))
    with open(path, "wb") as fh:
        fh.write(dl_body)
    rec["download"] = {"ok": True}
    rec["file_path"] = path
    rec["bytes"] = len(dl_body)


def archive_file(code, out_dir, warc=None, delay=0.0, log=print,
                 seen_users=None):
    """Archive everything public about one file: its info page (filename,
    uploader, upload date, size, download count), then its bytes via the
    free-download flow, unless a CAPTCHA is encountered (recorded, not
    solved).

    `seen_users`, when given, is a dict the caller owns across a whole
    batch (one WARC/item). The first time a given uploader's username is
    seen, their `/users/<username>` profile page (see archive_profile) is
    fetched too and the result cached in the dict; later files by the same
    uploader within the same batch reuse the cached record instead of
    refetching a page that cannot have changed in the meantime. This is
    the real mechanism `tstorage_items.py`'s own docstring predicted as a
    'future enhancement' -- the catalogue listing that discovers files
    never exposes an uploader's username per row (confirmed live), so a
    username is only ever learned from a file's own page, which makes the
    grab pipeline the only place this can happen, not the seeder."""
    rec = {"id": code, "status": None, "page_url": None, "details": None,
          "download": None, "file_path": None, "bytes": None,
          "outlinks": [], "uploader_profile": None}

    page_url = "%s/%s" % (BASE, code)
    rec["page_url"] = page_url
    status1, text1, hdrs1, first_hop_hdrs = fetch_file_page(code, log=log)
    if status1 is None:
        rec["status"] = "http_error"
        return rec
    _record(warc, "response", page_url, b"", first_hop_hdrs, "text/html")
    download_url = "%s/download" % BASE
    _record(warc, "response", download_url,
           text1.encode("utf-8", "replace"), hdrs1, "text/html")
    if is_not_found(text1):
        rec["status"] = "not_found"
        return rec
    if status1 != 200:
        rec["status"] = "http_%d" % status1
        return rec
    details = parse_details(text1)
    rec["details"] = details
    log("file %s: %s" % (code, details.get("filename")))

    uploader = details.get("uploader")
    if uploader and seen_users is not None:
        if uploader not in seen_users:
            seen_users[uploader] = archive_profile(
                uploader, out_dir, warc=warc, delay=delay, log=log)
        rec["uploader_profile"] = seen_users[uploader]

    more_files = [m.group(1) for m in MORE_FILES_RE.finditer(text1)]
    rec["outlinks"] = extract_outlinks([details.get("filename")])
    write_outlinks_sidecar(page_url, rec["outlinks"], out_dir, "file_%s" % code,
                          warc)
    rec["related_files"] = more_files

    if delay:
        time.sleep(delay)
    attempt_download(code, out_dir, rec, warc, log)
    rec["status"] = "archived"
    return rec


USER_FILES_RE = re.compile(
    r'<a href="https://tstorage\.info/([a-zA-Z0-9]{8,16})"')


def archive_profile(username, out_dir, warc=None, delay=0.0, log=print):
    """Archive one uploader's thin public profile page: just a (capped,
    unpaginated) list of their public files -- most of its value already
    duplicated by the catalogue walk that discovers files in the first
    place, but still real, public site content."""
    rec = {"id": username, "status": None, "page_url": None,
          "files_listed": [], "outlinks": []}
    page_url = "%s/users/%s" % (BASE, username)
    rec["page_url"] = page_url
    status, body, hdrs = http_request(page_url)
    text = body.decode("utf-8", "replace")
    _record(warc, "response", page_url, body, hdrs, "text/html")
    if status == 404 or is_not_found(text):
        rec["status"] = "not_found"
        return rec
    if status != 200:
        rec["status"] = "http_%d" % status
        return rec
    rec["files_listed"] = sorted(set(USER_FILES_RE.findall(text)))
    log("user %s: %d file(s) listed" % (username, len(rec["files_listed"])))
    rec["status"] = "archived"
    return rec
