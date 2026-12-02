# tstorage-grab — submission brief

ArchiveTeam-style warrior project for tstorage.info, a free, 3DCG/MMD-
focused file host running XFileSharing Pro. Companion to `README.md` (full
write-up). This brief is the short form for a reviewer deciding whether to
look further.

**Status: the archiver core and item supply both exist and are tested
end-to-end against the live site, including the full, unmodified
`run-warrior3` appliance. No real ArchiveTeam tracker, channel, or project
id exists for it.**

---

## 0. Why this, why now

tstorage.info has no public closure announcement of its own. The case for
timeliness here is the same category-level precedent already documented for
this project's bowlroll.net sibling, which applies with equal force: a
same-community file host for this exact kind of content (3DCG/MMD assets --
tstorage.info's own FAQ restricts uploads to "content that is 3DCG in
nature") disappearing with little or no warning is not a hypothetical --
**uploader.jp**, a ~20-year-old free Japanese file host used for the
adjacent UTAU/MMD/vocaloid-materials community, announced its closure on
2026-10-23 and completed deleting every file it held on 2026-11-25, roughly
a week before this was written. Small, single-operator, ad- or donation-
funded file hosts in this exact niche have a demonstrated, recent, concrete
failure mode, not an abstract one.

A second, independent signal specific to tstorage.info itself: its server's
TLS certificate chain is misconfigured (missing intermediate -- see
README), a detail invisible to ordinary visitors (browsers paper over it
via AIA chasing) but the kind of small maintenance gap that tends to
accumulate on a site running on inertia. This is stated as a signal worth
noting, not proof of anything -- the site is live, serving real traffic,
and its catalogue of 32,068 files is still growing day to day (confirmed:
newest entries at submission time were uploaded "3 days ago").

## 1. What this project is, in brief

Two repos, mirroring this warrior's bowlroll.net/deviantart.com siblings:

* **`tstorage-grab`** (this repo) -- the warrior pipeline. `tstorcore.py`
  archives one file (info page + bytes via the free-download flow) or one
  uploader's thin profile page; `pipeline.py` wires that into a seesaw
  pipeline producing `.warc.zst`/`.warc.gz`.
* **`tstorage-items`** -- the seeder. Walks the site's own public catalogue
  (there is no sequential file-id space -- codes are opaque, effectively
  random 12-character strings), in full or incremental mode.

## 2. Corpus size: a real estimate, not a guess

Methodology: 20 uniform-random catalogue pages sampled from the full
`[1, 1069]` page range, reading each listed file's size directly off the
catalogue row (the site shows it inline, no per-file visit needed for this
estimate).

| | measured |
|---|---:|
| pages sampled | 20 |
| files observed | 599 |
| mean file size | 29.1 MB |
| size range observed | 2 KB – 192.8 MB |
| catalogue total (confirmed via its own footer) | 32,068 files |
| **estimated total corpus** | **≈ 912 GB** |

Unlike bowlroll.net (this project's sibling, where 0/34 sampled live files
were openly downloadable), **every file tested on tstorage.info downloaded
successfully with no gate at all** -- across every size class tried (1.9 KB
to 106 MB), no CAPTCHA, wait timer, login wall, or premium-only restriction
was ever triggered. This project's byte-coverage prospects are
correspondingly much better: essentially the full ~912 GB estimate, not
just metadata, modulo whatever fraction of uploads the uploader never
marked public in the first place (invisible to this project by
construction -- see README "What is NOT archived").

## 3. Comprehensiveness

* **File pages**: filename, uploader, upload date, size, download count,
  and a short same-uploader "more files" cross-reference list -- everything
  the info page exposes.
* **File bytes**: via the real free-download flow (cookie -> info page ->
  POST `download2` with a required `Referer` header -> tokenized direct
  URL), confirmed byte-exact against the site's own reported byte count
  (57,047,228 bytes requested and received, matching the share-code
  textarea's own embedded count, for the file used in live testing).
* **Uploader profile pages**: thin (file list only, no bio/avatar), sourced
  directly from each file's own page rather than independently seeded --
  the catalogue listing never exposes a username per row (confirmed live),
  so `archive_file()` fetches a newly-seen uploader's profile itself and
  caches the record (`seen_users`) so a second file by the same uploader
  in one batch doesn't refetch it. Confirmed live: fetching two real files
  by the same uploader in sequence triggered exactly one `/users/<username>`
  request.
* **Outlinks**: collected from the one free-text field this site exposes
  per file (the filename itself), as candidates for ArchiveTeam's URLs
  project, via the same real backfeed mechanism (`warcutil.submit_backfeed`)
  this warrior's siblings implement -- off by default, no key issued.
* **A genuine TLS misconfiguration** (missing intermediate certificate)
  is worked around correctly (AIA-chased, pinned, full verification kept
  intact) rather than papered over with `verify=False` -- see README.

## 4. Test status

```
$ python3 tests/test_core.py      # 12 assertions, all pass
$ python3 tests/test_pipeline.py  # 10 assertions, all pass
```

(`tstorage-items` has its own `tests/test_items.py`, 5 assertions, all
pass.) All three suites pass on a fresh clone of the pushed repositories.

**The actual, unmodified ArchiveTeam Warrior appliance (`run-warrior3`) was
run against this project, live, end to end** -- the same standard this
warrior's bowlroll.net sibling's SUBMISSION.md documents, reusing the exact
same mock-Warrior-HQ/mock-tracker/real-rsync-daemon harness (adapted from
seesaw-kit's own `tests/hq_mock.py` and the real tracker protocol read
directly from `seesaw/tracker.py`). Only those AT-infrastructure endpoints
were mocked; the live tstorage.info site was left completely untouched.
Result: registered, installed, archived a real file and a real user
profile, uploaded a valid WARC via the real rsync daemon under the correct
naming convention, got a tracker `done` confirmation. The WARC passes
`warcio check`.

**A real bug found and fixed after this round of validation:** a sibling
project (`newsmth-grab`), while adding the identical outlinks feature
this project already had, found that `urlsplit()` can raise `ValueError`
("Invalid IPv6 URL") on some real URL-shaped text instead of just
finding no hostname -- a previously undiscovered latent crash risk in
`extract_outlinks()`, present here too (just never triggered by this
project's own sampled real content). Fixed with a `try/except`, with a
regression test.

## 5. Still open

* **No real tracker, channel, or project id.** `tstorage-items`' output is
  a seed file an ArchiveTeam admin would need to load into a real tracker
  queue.
* **Corpus-size estimate (§2) is from a 20-page / 599-file sample.** Good
  for order-of-magnitude; a reviewer wanting tighter bounds could sample
  more pages (cheap -- no per-file visit needed, just more catalogue
  fetches).
* **The pinned TLS intermediate certificate expires 2027-05-21** (see
  README/`tstorcore.py`) and will need a one-time manual refresh after that
  if this project is still running.
* Recommended concurrency (2) and the IP-visibility note (README "Before
  you run this") are this project's own precautionary defaults, not
  measured ceilings -- there is no real-world run yet to revise them from.

---

Code: `tstorage-grab` (this repo, MIT) + `tstorage-items` (companion seeder
repo). Full write-up: `README.md`.
