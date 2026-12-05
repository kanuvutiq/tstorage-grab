# encoding=utf8
"""ArchiveTeam warrior pipeline for tstorage.info.

Item names (as handed out by the tracker):

    file:<code>        one file's info page (filename, uploader, upload
                        date, size, download count, "more files from this
                        user" list) and its bytes via the free-download flow
    user:<username>    one uploader's thin public profile page (just a list
                        of their public files -- no bio/avatar; most of its
                        value is already covered by the catalogue walk that
                        discovers files in the first place, but it is still
                        real, public site content)

Every file's info page is visible to anyone with no account, and so is the
free-download flow (XFileSharing's standard cookie -> info-page -> POST
download2 -> time-limited direct-download-URL sequence -- see tstorcore.py's
module docstring for the live-traced details). No CAPTCHA, wait timer, or
premium-only gate was ever triggered across every file size class tested
(1.9 KB to 106 MB); this pipeline still detects and flags a CAPTCHA if one
appears rather than attempting to solve it, the same "never bypass an access
control" rule this warrior's bowlroll.net/deviantart.com siblings follow.

There is no sequential file-id space to walk (tstorage.info's codes are
opaque, effectively-random 12-character strings) -- discovery is entirely
the catalogue walk `tstorage-items` (the seeder) does; see that repo.

###########################################################################
Deployment
###########################################################################
`tstorcore.py` and `warcutil.py` live at the repo root alongside this file --
required by `grab-base-df`'s own Dockerfile/`Warrior.install_project()`
git-clone path, which both expect `pipeline.py` at the repository root.

    run-pipeline --concurrent 2 pipeline.py YOURNICKHERE
"""
from __future__ import annotations

import collections
import collections.abc
import hashlib
import json
import os
import re
import shutil
import socket
import sys
import tempfile
import time

for _name in ("MutableMapping", "Mapping", "MutableSequence", "Sequence",
             "Callable", "Iterable", "Container"):
    if not hasattr(collections, _name):
        setattr(collections, _name, getattr(collections.abc, _name))

_IS_WORKER = (__name__ == "__main__" and "--worker" in sys.argv[1:])

if not _IS_WORKER:
    import seesaw
    from seesaw.config import realize, NumberConfigValue
    from seesaw.externalprocess import ExternalProcess
    from seesaw.item import ItemInterpolation, ItemValue
    from seesaw.pipeline import Pipeline
    from seesaw.project import Project
    from seesaw.task import SimpleTask, LimitConcurrent
    from seesaw.tracker import GetItemFromTracker, PrepareStatsForTracker, \
        UploadWithTracker, SendDoneToTracker
else:
    class _DummyTask(object):
        pass
    SimpleTask = ExternalProcess = PrepareStatsForTracker = _DummyTask
    UploadWithTracker = SendDoneToTracker = _DummyTask


def _version_tuple(text):
    return tuple(int(p) for p in re.findall(r"\d+", text)[:3])


if not _IS_WORKER and _version_tuple(seesaw.__version__) < (0, 8, 5):
    raise Exception("This pipeline needs seesaw version 0.8.5 or higher "
                    "(found %s)." % seesaw.__version__)

try:
    HERE = os.path.dirname(os.path.abspath(__file__))
except NameError:
    HERE = os.getcwd()
sys.path.insert(0, HERE)   # tstorcore.py/warcutil.py live right here, repo root
import tstorcore                                           # noqa: E402
import warcutil
from warcutil import WarcWriter, SOFTWARE, fetch_zstd_dict_meta, \
    submit_backfeed, verify_warc_integrity                                        # noqa: E402

###########################################################################
VERSION = "20261202.01"
USER_AGENT = tstorcore.UA
OPERATOR = "Archive Team"
TRACKER_ID = "tstorage"
TRACKER_HOST = "legacy-api.arpa.li"
MULTI_ITEM_SIZE = 15   # files can be large (seen up to 106 MB in testing);
                      # a smaller batch than a plain-HTML-only project keeps
                      # one WARC's run time sane

# No robots.txt exists on tstorage.info at all (confirmed: the path falls
# through to the ordinary homepage, not a 404 or a real robots file) -- so
# there is no Crawl-delay or Disallow to even consider. DELAY below is
# this project's own, entirely self-imposed politeness choice.
DELAY = float(os.environ.get("TS_DELAY", "2.0"))

# Entirely optional, off by default: ArchiveTeam's real, live, automated path
# for feeding a grab's discovered outlinks into the separate URLs project
# (tracker `urls`) -- confirmed from the official *-grab projects' own lua
# sources (see warcutil.submit_backfeed's docstring for the citations), not
# speculative. The key is a project-and-queue-specific credential only
# ArchiveTeam issues when a project is actually registered; this project has
# none (see README/SUBMISSION.md), so this stays unset, and submission falls
# back to the sidecar-only collection it has always done. NEVER set this to
# another project's real key -- that would submit this project's discovered
# outlinks into a live production queue under someone else's project
# identity, without authorization.
URLS_BACKFEED_KEY = os.environ.get("TS_URLS_BACKFEED_KEY") or None

class ZstdDict(object):
    """Cached dictionary fetcher (30-minute TTL, matching ArchiveTeam/deviantart-grab).
    Caches negative (unavailable/404) lookups too so unregistered projects fall
    back to gzip without probing legacy-api.arpa.li on every work unit."""
    created = 0.0
    data = None
    dict_id = None
    dict_path = None
    _cache_dir = None

    @classmethod
    def _get_cache_dir(cls):
        if cls._cache_dir:
            return cls._cache_dir
        for cand_base in (os.environ.get("DATA_DIR"),
                          os.path.expanduser("~/.cache/archiveteam"),
                          tempfile.gettempdir()):
            if not cand_base:
                continue
            cand = os.path.join(cand_base, "zstdict")
            try:
                os.makedirs(cand, exist_ok=True)
                cls._cache_dir = cand
                return cand
            except OSError:
                continue
        return None

    @classmethod
    def get_dict(cls):
        now = time.time()
        if cls.created and (now - cls.created) < 1800:
            return cls.data, cls.dict_id, cls.dict_path
        cls.created = now
        try:
            import zstandard  # noqa: F401
        except ImportError:
            cls.data, cls.dict_id, cls.dict_path = None, None, None
            return None, None, None
        cache_dir = cls._get_cache_dir()
        zdict, zid = fetch_zstd_dict_meta(TRACKER_ID, cache_dir=cache_dir)
        cls.data = zdict
        cls.dict_id = zid
        cls.dict_path = (
            os.path.join(cache_dir, "zstdict-%s-%s.zst" % (TRACKER_ID, zid))
            if (zdict and zid and cache_dir) else None
        )
        return cls.data, cls.dict_id, cls.dict_path


ZSTD_DICT, ZSTD_DICT_ID = None, None
WARC_EXT = "gz"


###########################################################################
class CheckIP(SimpleTask):
    """Standard ArchiveTeam proxy/firewall detector."""

    def __init__(self):
        SimpleTask.__init__(self, "CheckIP")
        self._counter = 0

    def process(self, item):
        if self._counter <= 0:
            item.log_output("Checking IP address.")
            ip_set = set()
            for host in ("twitter.com", "youtube.com",
                         "microsoft.com", "icanhas.cheezburger.com",
                         "archiveteam.org"):
                ip_set.add(socket.gethostbyname(host))
            if len(ip_set) != 5:
                item.log_output("Got IP addresses: {0}".format(ip_set))
                item.log_output(
                    "Are you behind a firewall/proxy? That is a big no-no!")
                raise Exception(
                    "Are you behind a firewall/proxy? That is a big no-no!")
            self._counter = 10
        else:
            self._counter -= 1


class ResolveItem(SimpleTask):
    """Split `item_name` (NUL-separated `file:<code>`/`user:<username>`
    entries) into sub-items."""

    def __init__(self):
        SimpleTask.__init__(self, "ResolveItem")

    def process(self, item):
        names = [n for n in item["item_name"].split("\0") if n.strip()]
        if not names:
            raise Exception("empty item_name")
        subitems = []
        for name in names:
            m = re.match(r"^(file|user):([A-Za-z0-9_.-]+)$", name)
            if not m:
                raise Exception("Unknown item type in %r (expected "
                                "file:<code> or user:<username>)" % name)
            subitems.append({"name": name, "type": m.group(1), "id": m.group(2)})
        item["subitems"] = subitems
        item["item_count"] = len(subitems)
        item["item_value"] = subitems[0]["id"]
        item.log_output("resolved %d item(s); first: %s"
                 % (len(subitems), subitems[0]["name"]))


class PrepareDirectories(SimpleTask):
    def __init__(self, warc_prefix):
        SimpleTask.__init__(self, "PrepareDirectories")
        self.warc_prefix = warc_prefix

    def process(self, item):
        item_name = item["item_name"]
        item_name_hash = hashlib.sha1(item_name.encode("utf8")).hexdigest()
        dirname = "/".join((item["data_dir"], item_name_hash))

        if os.path.isdir(dirname):
            shutil.rmtree(dirname)
        os.makedirs(dirname)

        item["item_dir"] = dirname
        item["item_name_hash"] = item_name_hash
        item["warc_file_base"] = "%s-%s-%s" % (
            self.warc_prefix, item_name_hash, time.strftime("%Y%m%d-%H%M%S"))
        zdict, zid, zpath = ZstdDict.get_dict()
        item["warc_ext"] = "zst" if (zdict and zid) else "gz"
        item["dict_project"] = TRACKER_ID
        item["dict_id"] = zid or ""
        item["zstd_dict_path"] = zpath
        item["warc_path"] = "%(item_dir)s/%(warc_file_base)s.warc.%(warc_ext)s" % item
        if zdict and zid:
            item["upload_warc_name"] = "%(warc_file_base)s.%(dict_project)s.%(dict_id)s.warc.zst" % item
        else:
            item["upload_warc_name"] = "%(warc_file_base)s.warc.gz" % item
        item["upload_warc_path"] = os.path.join(item["data_dir"], item["upload_warc_name"])
        item["data_txt_path"] = "%(item_dir)s/%(warc_file_base)s_data.txt" % item
        item["upload_data_txt_path"] = os.path.join(
            item["data_dir"], "%(warc_file_base)s_data.txt" % item)
        open(item["warc_path"], "w").close()
        open(item["data_txt_path"], "w").close()


def _result_summary(d):
    rec = d["record"]
    if d["type"] == "file":
        profile = rec.get("uploader_profile")
        return {"name": d["name"], "id": rec["id"],
               "filename": (rec["details"] or {}).get("filename"),
               "size_display": (rec["details"] or {}).get("size_display"),
               "downloaded": (rec.get("download") or {}).get("ok"),
               "download_reason": (rec.get("download") or {}).get("reason"),
               "bytes": rec.get("bytes"),
               "outlinks": rec.get("outlinks") or [],
               "uploader": (rec["details"] or {}).get("uploader"),
               "uploader_profile_status": profile["status"] if profile else None}
    return {"name": d["name"], "id": rec["id"],
           "files_listed_count": len(rec.get("files_listed") or []),
           "outlinks": rec.get("outlinks") or []}


def run_archive_item(item, log=print):
    """Run the archiver across every sub-item in `item` and write the WARC."""
    warc_path = item.get("warc_path") or ("%(item_dir)s/%(warc_file_base)s.warc." + item.get("warc_ext", "gz")) % item
    zdict = None
    zpath = item.get("zstd_dict_path")
    if zpath and os.path.exists(zpath):
        with open(zpath, "rb") as _zfh:
            zdict = _zfh.read()
    warc = WarcWriter(warc_path,
                      compress="zstd" if zdict else "gzip",
                      zstd_dict=zdict,
                      extra_fields={
                          "operator": OPERATOR,
                          "http-header-user-agent": USER_AGENT,
                          "x-wget-at-project-version": VERSION,
                          "x-wget-at-project-name": TRACKER_ID,
                          "x-wget-at-project-item-name":
                              item["item_name"].replace("\0", " ")[:200],
                          "x-wget-at-project-item-count": str(item["item_count"]),
                          "archiver": SOFTWARE,
                      })
    started = time.time()
    done, bad = [], []
    gated = 0
    # Shared across every "file" sub-item in this one WARC: the
    # catalogue walk that seeds files never exposes an uploader's
    # username (confirmed live), so a username is only ever learned
    # from a file's own page. Without this, an uploader with several
    # files in one batch would have their thin, unpaginated profile
    # page refetched once per file for no reason.
    seen_users = {}
    try:
        for sub in item["subitems"]:
            try:
                if sub["type"] == "file":
                    rec = tstorcore.archive_file(
                        sub["id"], item["item_dir"], warc=warc, delay=0.3,
                        log=log, seen_users=seen_users)
                else:
                    rec = tstorcore.archive_profile(
                        sub["id"], item["item_dir"], warc=warc, delay=0.3,
                        log=log)
            except Exception as exc:
                bad.append((sub["name"], "%s: %s" % (type(exc).__name__, exc)))
                log("  sub-item failed %s: %s" % (sub["name"], exc))
                time.sleep(DELAY)
                continue
            if rec["status"] == "not_found":
                log("  %s: not found (archived)" % sub["name"])
                done.append({"name": sub["name"], "type": sub.get("type"), "record": rec})
                time.sleep(DELAY)
                continue
            if rec["status"] != "archived":
                bad.append((sub["name"], rec["status"]))
                log("  %s: %s" % (sub["name"], rec["status"]))
                time.sleep(DELAY)
                continue
            if sub["type"] == "file" and not (rec.get("download") or {}).get("ok"):
                gated += 1
            done.append({"name": sub["name"], "type": sub["type"], "record": rec})
            time.sleep(DELAY)
    finally:
        warc.close()

    if not done:
        with open("%(item_dir)s/%(warc_file_base)s_bad-items.txt" % item, "w",
                  encoding="utf-8") as fh:
            for name, _why in bad:
                fh.write("%s\n" % name)
        item["bad_items"] = [b[0] for b in bad]
        item["bad_item_reasons"] = dict(bad)
        if os.path.exists(warc_path):
            os.remove(warc_path)
        log("all %d sub-item(s) failed transiently; marked bad for tracker retry"
            % len(item["subitems"]))
        return item

    with open("%(item_dir)s/%(warc_file_base)s_bad-items.txt" % item, "w",
              encoding="utf-8") as fh:
        for name, _why in bad:
            fh.write("%s\n" % name)
    item["bad_items"] = [b[0] for b in bad]
    item["bad_item_reasons"] = dict(bad)

    if URLS_BACKFEED_KEY:
        all_outlinks = []
        seen_outlinks = set()
        for d in done:
            for url in (d["record"].get("outlinks") or []):
                if url not in seen_outlinks:
                    seen_outlinks.add(url)
                    all_outlinks.append(url)
        if all_outlinks:
            submit_backfeed(all_outlinks, URLS_BACKFEED_KEY,
                           log=log)

    with open("%(item_dir)s/%(warc_file_base)s_data.txt" % item, "w",
              encoding="utf-8") as fh:
        fh.write(json.dumps({
            "item": item["item_name"][:200],
            "item_count": item["item_count"],
            "archived": len(done),
            "failed": len(bad),
            "gated": gated,
            "bad_items": [b[0] for b in bad],
            "bad_item_reasons": dict(bad),
            "pipeline_version": VERSION,
            "archiver": SOFTWARE,
            "seconds": round(time.time() - started, 2),
            "results": [_result_summary(d) for d in done],
        }, default=str) + "\n")

    log("item complete: %d/%d archived (%d gated), %d failed, %.1fs"
             % (len(done), item["item_count"], gated, len(bad),
                time.time() - started))


class ArchiveItem(ExternalProcess):
    """Non-blocking download stage running in a child OS process so Tornado's
    IOLoop stays responsive for concurrent items, uploads, and UI heartbeats."""

    def __init__(self):
        ExternalProcess.__init__(
            self,
            name="ArchiveItem",
            args=[sys.executable, os.path.join(HERE, "pipeline.py"), "--worker"],
            max_tries=1,
            accept_on_exit_code=[0],
            env=dict(os.environ, PYTHONIOENCODING="utf-8"),
        )

    def stdin_data(self, item):
        payload = {
            "item_name": item["item_name"],
            "item_dir": item["item_dir"],
            "warc_file_base": item["warc_file_base"],
            "warc_ext": item.get("warc_ext", "gz"),
            "warc_path": item.get("warc_path"),
            "item_count": item["item_count"],
            "subitems": item["subitems"],
            "item_type": item.get("item_type"),
            "item_value": item.get("item_value"),
            "dict_id": item.get("dict_id"),
            "zstd_dict_path": item.get("zstd_dict_path"),
        }
        return json.dumps(payload).encode("utf-8")


class SetBadUrls(SimpleTask):
    def __init__(self):
        SimpleTask.__init__(self, "SetBadUrls")

    def process(self, item):
        item["item_name_original"] = item["item_name"]
        items = item["item_name"].split("\0")
        items_lower = [n.lower() for n in items]
        path = "%(item_dir)s/%(warc_file_base)s_bad-items.txt" % item
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as fh:
                for aborted in fh:
                    aborted = aborted.strip().lower()
                    if not aborted:
                        continue
                    try:
                        index = items_lower.index(aborted)
                    except ValueError:
                        item.log_output("bad-items lists unknown id %r" % aborted)
                        continue
                    item.log_output("Item %s is aborted." % aborted)
                    items.pop(index)
                    items_lower.pop(index)
        item["item_name"] = "\0".join(items)


class CheckIntegrity(SimpleTask):
    def __init__(self):
        SimpleTask.__init__(self, "CheckIntegrity")

    def process(self, item):
        if len(item["item_name"]) == 0:
            item.log_output("Skipping CheckIntegrity.")
            return
        warc_path = item.get("warc_path") or (
            "%(item_dir)s/%(warc_file_base)s.warc.%(warc_ext)s" % item)
        zdict = None
        zpath = item.get("zstd_dict_path")
        if zpath and os.path.exists(zpath):
            with open(zpath, "rb") as fh:
                zdict = fh.read()
        warcutil.verify_warc_integrity(warc_path, zstd_dict=zdict, log=item.log_output)


class MaybePrepareStatsForTracker(PrepareStatsForTracker):
    def process(self, item):
        if len(item["item_name"]) == 0:
            item["stats"] = {}
            return
        return super(MaybePrepareStatsForTracker, self).process(item)


class MaybeUploadWithTracker(UploadWithTracker):
    def enqueue(self, item):
        if len(item["item_name"]) == 0:
            item.log_output("Skipping UploadWithTracker.")
            return self.complete_item(item)
        return super(MaybeUploadWithTracker, self).enqueue(item)


class MaybeSendDoneToTracker(SendDoneToTracker):
    def enqueue(self, item):
        if len(item["item_name"]) == 0:
            return self.complete_item(item)
        return super(MaybeSendDoneToTracker, self).enqueue(item)


class MoveFiles(SimpleTask):
    def __init__(self):
        SimpleTask.__init__(self, "MoveFiles")

    def process(self, item):
        if len(item["item_name"]) == 0:
            shutil.rmtree("%(item_dir)s" % item, ignore_errors=True)
            return
        warc_path = item.get("warc_path") or (
            "%(item_dir)s/%(warc_file_base)s.warc.%(warc_ext)s" % item)
        upload_warc_path = item.get("upload_warc_path") or (
            "%(data_dir)s/%(warc_file_base)s.warc.gz" % item)
        if os.path.exists("%(item_dir)s/%(warc_file_base)s.warc" % item):
            raise Exception("WARC was not compressed -- check warcutil output")
        if not os.path.exists(warc_path) or not os.path.getsize(warc_path):
            raise Exception("WARC is empty -- nothing was captured")
        os.rename(warc_path, upload_warc_path)
        # The real ArchiveTeam convention (confirmed directly from
        # pastebin-grab/reddit-grab/egloos-grab/github-grab/recroom-grab's own
        # live source -- all current, some updated within days of this check)
        # uploads the WARC AND its `_data.txt` stats sidecar together, as two
        # files in one RsyncUpload -- `files=[...warc.zst,
        # ..._data.txt]` in every one of those real pipelines.
        # RsyncUpload (what every one of those real projects actually uses,
        # same as this one) has no single-file restriction; that limit only
        # applies to the CurlUpload fallback path seesaw itself supports,
        # which none of them use. Promote `_data.txt` here too, before the
        # item_dir it currently lives in gets removed, or the per-item
        # archived/failed/outlinks/sub-item stats this records are lost
        # instead of landing in the real upload.
        data_txt_path = item.get("data_txt_path") or (
            "%(item_dir)s/%(warc_file_base)s_data.txt" % item)
        upload_data_txt_path = item.get("upload_data_txt_path") or (
            "%(data_dir)s/%(warc_file_base)s_data.txt" % item)
        if os.path.exists(data_txt_path):
            os.rename(data_txt_path, upload_data_txt_path)
        shutil.rmtree("%(item_dir)s" % item)


def get_hash(filename):
    with open(filename, "rb") as in_file:
        return hashlib.sha1(in_file.read()).hexdigest()


CWD = HERE
PIPELINE_SHA1 = get_hash(os.path.join(CWD, "pipeline.py"))
TSTORCORE_SHA1 = get_hash(os.path.join(CWD, "tstorcore.py"))
WARCUTIL_SHA1 = get_hash(os.path.join(CWD, "warcutil.py"))


def stats_id_function(item):
    return {
        "pipeline_hash": PIPELINE_SHA1,
        "tstorcore_hash": TSTORCORE_SHA1,
        "warcutil_hash": WARCUTIL_SHA1,
        "python_version": sys.version,
    }


###########################################################################
if not _IS_WORKER:
    project = Project(
        title="TStorage",
        project_html="""
        <img class="project-logo" alt="logo"
             src="https://tstorage.info/favicon.ico" height="50px"/>
        <h2>tstorage.info
            <span class="links">
                <a href="https://tstorage.info/">Website</a> &middot;
                <a href="https://tracker.archiveteam.org/tstorage/">Leaderboard</a>
            </span>
        </h2>
        <p>3DCG/MMD file-host pages and the files themselves, via the site's
        ordinary free-download flow.</p>
        """,
    )

    pipeline = Pipeline(
        CheckIP(),
        GetItemFromTracker("https://%s/%s/multi=%d/"
                           % (TRACKER_HOST, TRACKER_ID, MULTI_ITEM_SIZE),
                           downloader, VERSION),
        ResolveItem(),
        PrepareDirectories(warc_prefix="tstorage"),
        ArchiveItem(),
        SetBadUrls(),
        CheckIntegrity(),
        MaybePrepareStatsForTracker(
            defaults={"downloader": downloader, "version": VERSION},
            file_groups={
                "data": [
                    ItemInterpolation("%(warc_path)s")
                ]
            },
            id_function=stats_id_function,
        ),
        MoveFiles(),
        LimitConcurrent(
            NumberConfigValue(min=1, max=4, default="1",
                              name="shared:rsync_threads", title="Rsync threads",
                              description="The maximum number of concurrent uploads."),
            MaybeUploadWithTracker(
                "https://%s/%s" % (TRACKER_HOST, TRACKER_ID),
                downloader=downloader,
                version=VERSION,
                files=[
                    ItemInterpolation("%(upload_warc_path)s"),
                    ItemInterpolation("%(upload_data_txt_path)s")
                ],
                rsync_target_source_path=ItemInterpolation("%(data_dir)s/"),
                rsync_extra_args=[
                    "--recursive",
                    "--partial",
                    "--partial-dir", ".rsync-tmp",
                    "--min-size", "1",
                    "--no-compress",
                    "--compress-level", "0"
                ]
            ),
        ),
        MaybeSendDoneToTracker(
            tracker_url="https://%s/%s" % (TRACKER_HOST, TRACKER_ID),
            stats=ItemValue("stats")
        )
    )


def _worker_main():
    payload = json.load(sys.stdin)
    run_archive_item(payload, log=lambda m: print(m, flush=True))
    return 0


if _IS_WORKER:
    sys.exit(_worker_main())
