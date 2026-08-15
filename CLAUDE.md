# Poipiku Downloader — Claude Context

Personal tool that downloads images from [poipiku.com](https://poipiku.com)
artists, including multi-image galleries and password-gated posts.

**This is its own git repo.** It lives at `…/Personal/MediaWebsites/Poipiku.com/`,
a sibling of the other downloaders, with its own history. It used to sit *inside*
the `BlueSkyDownload/` working tree; it was moved out on 2026-08-14, so never
commit these files to blueskyDownload (which never tracked them).
See `../../CLAUDE.md` and the workspace root `CLAUDE.md` for the isolation rules.

- **Platform:** Arch/CachyOS, x86_64, system Python 3 (deps via pacman, no venv)
- **XDG config:** `~/.config/poipikudownload/`
- **Default output:** `~/Pictures/Poipiku`
- **Git author:** `Cesar Rodriguez <tamalero@gmail.com>`, pinned in this repo's
  local config. This is a `Personal/` project, so it takes the personal address —
  see the git-author hard rule in the workspace root `CLAUDE.md`.
- **Remote:** `origin` → **https://github.com/Tamalero/PoipikuDownload** (public,
  since 2026-08-15). `main` tracks `origin/main`. Cesar chose the real address
  over the GitHub noreply alias for this repo — that choice is already made, do
  not "fix" it back.
- **Released:** `v1.0.0`, with the AppImage + `.zsync` attached. See Packaging.

---

## Publishing hygiene — keep this repo generic

**This repo is public.** No real Poipiku account, post, or password may appear
anywhere in the tree or in commit history. Use placeholders in all docs, help
text, comments and UI strings: `<user-id>`, `<tag>`, `<pw>`, `@handle`,
`artistname`, and `1234` / `1234567` for illustrative ids.

> ⚠️ The margin for error is gone. Until 2026-08-15 a slip was recoverable with
> a history rewrite because nothing had ever been pushed. Now anything committed
> and pushed is **public immediately and permanently** — forks, clones and the
> GitHub API keep unreachable blobs alive, so a rewrite no longer undoes it.
> Scrub *before* `git push`, never after. Run live artists against the working
> tree only, and keep their ids out of anything you commit.

`README.md` in particular is **general instructions only** — no worked example
tied to a real artist.

When adding a finding that came from a live page, describe the *behaviour*, not
the account: "posts have been observed that are password-gated while marked only
`R15 Follower`" rather than naming the post. The engineering value survives; the
traceability does not.

**Search full-width digits too.** The 2026-08-11 scrub missed a real post
password because it had been written in **full-width digits**, which no
half-width grep for the same numerals finds. Search both forms — and remember
the same trap applies to full-width Latin letters (`Ａ-Ｚａ-ｚ`).

Before any push, check both the tree and the history:

```bash
git grep -nE "<identifier>" $(git rev-list --all)
```

Scrubbing the working tree alone is **not** enough — old blobs stay reachable in
history and get pushed with it.

---

## Files

```
poipiku.py             core library + argparse CLI
gui.py                 PyQt6 frontend (imports poipiku as pk; no logic of its own)
run-gui.fish           fish launcher with a dependency check
build-appimage.fish    AppImage build (fish — runs here only)
packaging/
  entry.py             single entry point; `--cli` picks the CLI, else the GUI
  AppRun               AppImage entry (bash — runs on the *user's* machine)
  poipikudownload.desktop
  poipikudownload.png  512px icon (+ -256 variant)
requirements.txt
README.md
```

## Dependencies

| Package | Needed for | Installed? |
|---|---|---|
| `python-requests` | all HTTP | yes |
| `python-pyqt6` | GUI | yes |
| `python-cryptography` | Fernet-encrypting the stored cookies | yes |
| `python-pyqt6-webengine` | **optional** — the built-in login window only | yes (6.11.0-1, added 2026-08-14) |

`gui.py` imports QtWebEngine lazily inside `LoginDialog.__init__`, so the app
runs fine without it; `_open_login` checks `webengine_installed()` first and
points the user at the cookies.txt import instead.

> ⚠️ **The lazy import only works because `main()` sets
> `AA_ShareOpenGLContexts` before constructing the `QApplication`.** Qt refuses
> to load `QtWebEngineWidgets` after a `QCoreApplication` exists unless that
> attribute is set, and it signals the refusal with an **`ImportError`** —
> indistinguishable from the package being absent. Never drop that attribute, and
> never decide "not installed" from a caught `ImportError`: use
> `webengine_installed()`, which asks the module finder without importing.

---

## Running

```bash
./run-gui.fish            # GUI — fish launcher, warns about missing deps first
python3 gui.py            # the same, directly
```

GUI flow: **File → Log in to Poipiku…** (or **Import cookies.txt…**), paste
artists one per line into the list — user id, profile URL, or `@handle` — then
**Start**.

```bash
# whole artist
python3 poipiku.py https://poipiku.com/<user-id>/
python3 poipiku.py <user-id> -o ~/Pictures/Poipiku

# one submission — chosen by the shape of the target, no flag needed
python3 poipiku.py https://poipiku.com/<user-id>/<post-id>.html
python3 poipiku.py <user-id>/<post-id>             # shorthand
python3 poipiku.py https://poipiku.com/<user-id>/<post-id>.html --all-posts

# maintenance
python3 poipiku.py --clean-placeholders -o ~/Pictures/Poipiku          # list
python3 poipiku.py --clean-placeholders -o ~/Pictures/Poipiku --apply  # act

# scoped runs
python3 poipiku.py <user-id> --pages 1 --limit 5   # quick sample
python3 poipiku.py <user-id> --tag <tag>           # per-artist tag filter
python3 poipiku.py <user-id> --flat --redownload   # no subfolder, refetch

# passwords
python3 poipiku.py <user-id> --ask                 # prompt on locked posts
python3 poipiku.py <user-id> --password <pw>       # extra candidates
python3 poipiku.py --remember <pw>                 # add to the global book
python3 poipiku.py <user-id> --locked-file ~/Pictures/Poipiku/<artist>/locked_<user-id>.json
python3 poipiku.py --forget                        # wipe the password book

# session
python3 poipiku.py --cookies ~/Downloads/cookies.txt
python3 poipiku.py --check-login                   # exit 0 = logged in
python3 poipiku.py --logout
```

Output: `<out>/<artist>/<artist>_<postid>_<nn>.jpg`. Existing files are skipped
unless `--redownload`.

**A login buys exactly one thing: follower-only posts** (anonymously they return
`-4`). Original-resolution downloads and `@handle` resolution work anonymously —
earlier notes claimed both needed a session, but that was two wrong endpoints
being misread as permission errors.

---

## The site's private API (reverse-engineered from `cdn.poipiku.com/assets/js/common-136.js`)

Base `https://poipiku.com`. The site is JSP; session cookie is `JSESSIONID`,
plus a long-lived `POIPIKU_LK` login key.

| Endpoint | Method | Params | Purpose |
|---|---|---|---|
| `/{uid}/{iid}.html` | GET | — | Post page: description, tags, gate classes, first image |
| `/IllustListPcV.jsp` | GET | `ID`, `PG`, `KWD` | Artist listing, 47–48 posts/page. `PG` is 0-based; an empty page means the end. `/{uid}/` is byte-identical to `PG=0`. |
| `/f/ShowAppendFileF.jsp` | POST | `UID`, `IID`, `PAS`, `MD`, `TWF` | **The "show all (+N)" call.** Returns `{result_num, html, tw_friendship}` |
| `/f/ShowIllustDetailF.jsp` | POST | `ID`, `TD`, `AD`, `PAS` | **The only way to get originals.** `ID` is the *user* id, `TD` the *illust* id — not the other way round. `AD=-1` means the post itself and returns every image; a sub id returns only the appended ones. Returns `{result:1, html}`; wrong params give `error_code:-3`. Works anonymously. Signatures last **60 s** |
| `/SearchUserByKeywordV.jsp` | GET | `KWD` | `@handle` → numeric id, from `href="/IllustListAppV.jsp?ID=…"`. Takes the keyword with or without its `@`. Works anonymously |
| `/LoginFormTwitter.jsp` | POST *(GET works)* | `CBPATH` | Starts the OAuth hop: 302 → `api.twitter.com/oauth/authenticate`, sets `JSESSIONID` + empty `POIPIKU_LK`. `CBPATH` is where to land afterwards |
| `/LoginFormFacebook.jsp` | POST | `CBPATH` | Same for the Facebook path — not used by the login window |

**There is no `LoginFormV.jsp`.** That path answers `200 {"result":-1}`, which is
what the login window used to render as a blank white page. The site's real
login entry is the home page's ログイン button, which POSTs to
`LoginFormTwitter.jsp` (`pk.LOGIN_START_URL` / `pk.LOGIN_TWITTER_URL`).

### `ShowAppendFileF.jsp` result codes

| `result_num` | Meaning |
|---|---|
| `>= 0` | Success — the value is the count of *additional* images |
| `-2` | Wrong password |
| `-4` | Login required (Twitter account must be linked) |
| `-5` | Twitter follower requirement not met |
| `-20` | Requires a retweet — **never auto-unlocked**, that would post to the user's Twitter |

### Gotchas found the hard way

- **A gated post's cover is a decoy image, not a hidden one.** Poipiku swaps the
  cover for a flat notice graphic — `R-18.png`, `warning.png`,
  `publish_follower.png`, `publish_login.png` — served from
  `cdn.poipiku.com/img/`. It arrives as an ordinary `<img>` with a normal size
  and a real JPEG/PNG body, so nothing downstream can tell it from art: it
  downloaded fine, sniffed as a JPEG, and landed as image `_01` of the post.
  The **CDN path is the only discriminator** — real art is always under a
  zero-padded user folder (`cdn.poipiku.com/001234567/012345678_….jpeg_640.jpg`).
  `is_placeholder()` tests that, and `_parse_images` drops them at the one point
  every caller goes through. Do not move the check downstream to a size or
  magic-number test; both say "valid image".
- **The notice graphic also broke the originals upgrade.** It sat in
  `result.images` but never in the detail view's reply, so `_upgrade`'s
  count-equality check failed and *every gated post silently kept 640 px* —
  that is what the old `detail view returned 1 images for 20 — keeping 640px`
  lines were. Filtering the placeholder on both sides fixes the pairing.
- **R-18 posts have no originals at all.** `ShowIllustDetailF.jsp` answers
  `AD=-1` on an R-18 post with the *signed notice graphic* and nothing else, and
  answers a sub id with `result:1` and no `<img>` whatsoever — verified against
  a logged-in session. So an empty `detail_images()` is a normal outcome, not a
  failure, and those posts correctly settle for 640 px. The site's own JS
  (`_showIllustDetail`) sends nothing extra, so there is no age-confirmation
  parameter being missed.
- **Signed original URLs expire after exactly 60 seconds** (measured:
  `Expires - now == 60` on every response). Any post with more images than fit
  in that window used to fail the rest with `403`: a 100-image post saved 46
  files and then logged 54 × `HTTP 403`, which reads like a permission problem
  and is not one. `download_post` now renews proactively at
  `SIGNATURE_TTL - SIGNATURE_MARGIN` and retries once on a 403. The renewal must
  re-sign the **whole** set and only accept it if the count still matches —
  pairing a partial set by position would rename images.
- **The `Password` CSS class is not reliable.** Posts have been observed that are
  password-gated while their markup carries only `R15 Follower`. `unlock()`
  therefore drives off the server's `-2`, never off the parsed class list. Do not
  "optimise" this back into a markup check.
- **Password gate is evaluated before the follower gate.** A correct password on
  a follower-only post moves the answer from `-2` to `-4`, which is how password
  correctness can be confirmed without being able to see the images.
- **Listing pages link each post twice** (caption anchor + thumbnail anchor), so
  `list_posts` de-duplicates inside the loop.
- **Originals cannot be reached by editing the URL, and are not login-gated.**
  Stripping `_640.jpg` off a CDN URL yields a path that 403s
  `<Code>MissingKey</Code>` — cdn.poipiku is CloudFront, and originals are
  served only against a signed `Expires`/`Signature`/`Key-Pair-Id` query string.
  `ShowIllustDetailF.jsp` hands the whole set over already signed, to anonymous
  callers too. The signature is short-lived, so `_upgrade()` asks per post and
  the download follows immediately. **A 403 here says "unsigned", never "log
  in"** — the old code read it as the latter and told the user so.
- **Not every "jpeg" is a JPEG.** Some originals are WebP, served as
  `application/octet-stream` from a path ending `.webp`, so neither the URL nor
  the `Content-Type` identifies them. `_extension_from_bytes` sniffs the magic
  number after download and renames. The skip-existing check therefore matches
  on the filename *stem*, or a `.webp` from a previous run would be fetched
  again every time.
- Images need a `Referer` header; the CDN 403s without one.
- Poipiku exposes no post date publicly (it's a paid POIPASS feature), so
  filenames use the post id, which is monotonic and sorts chronologically.

---

## Password handling

Two distinct cases, and the second is the hard one:

1. **Plain text in the description** — `pass 1234`, `パスワードは1234`,
   `合言葉：さくら`, full-width `１２３４`. `extract_passwords()` handles these.
   `_strip_particles` exists because `パスワードは1234` otherwise yields the
   particle `は` as a candidate.
2. **Puzzles / keywords** — "the password is this character's birthday", or a
   word from the artist's Twitter. Unguessable by design. The answer is to make
   solving one *once* permanent:
   - `PasswordBook` (`~/.config/poipikudownload/passwords.json`) stores
     `by_post`, `by_artist` and `global` pools. Anything that works is written
     back and retried first on later posts — artists reuse passwords heavily.
   - `ask_fn` prompts the human (CLI `--ask`, GUI dialog with the description).
   - Whatever is still locked lands in `locked_<uid>.json` in the output folder
     with each post's URL and description; fill in `password` and re-run with
     `--locked-file`.

Attempts are capped at 12 per post.

---

## Rate limiting

`robots.txt` asks for `Crawl-delay: 5`. Defaults are `DEFAULT_DELAY_MIN = 5.0`,
`DEFAULT_DELAY_MAX = 7.0` (randomised), plus `DEFAULT_IMAGE_DELAY = 0.5` for CDN
fetches. Keep these polite — the site is small and its pages carry an
「AI学習禁止・無断転載禁止」 notice.

---

## Threading model (`gui.py`)

- `DownloadWorker(QThread)` runs `pk.download_user` or `pk.download_single` per
  target; signals `log/error/progress/file_progress/preview/password_needed/done`.
- `password_needed` is a **blocking handshake**: the worker emits it, then waits
  on a `threading.Event` until the GUI thread calls `provide_password()`.
  `cancel()` also sets that event, so cancelling never deadlocks on an open
  prompt.
- `LoginChecker(QThread)` does the startup session check off the UI thread. It
  has no cancel — it is one request with a 30 s timeout — so `closeEvent` waits
  on it. **Both threads must be joined before the window goes away:** Qt calls
  `qFatal` (SIGABRT, no traceback) if a running `QThread` is destroyed, so
  quitting during the startup check used to abort the process.
- `CleanupWorker(QThread)` runs the notice-graphic scan for `CleanupDialog`
  (hashing thousands of files is far too slow for a click handler). It is
  cancellable, and the dialog joins it in **`done()`, not `closeEvent`** —
  `QDialog.reject()` does *not* go through `closeEvent`, so **Escape** would
  otherwise destroy a running thread and abort, bypassing the disabled Close
  button. `done()` is the one funnel every exit path shares.

---

## Verified working (2026-08-10)

Exercised against a live artist page on an anonymous session: listing
pagination across two pages (47 + 48 unique posts), a 25-image gallery expanded
and downloaded in full, a plain-text password from a description confirmed
accepted (the answer moved from `-2` to `-4`, i.e. past the password gate and
onto the follower gate), and the original-size fallback to 640 px detected
correctly.

The GUI was smoke-tested with `QT_QPA_PLATFORM=offscreen`: window construction,
the background login check, the password prompt dialog, and the clean
`ImportError` path when QtWebEngine is absent.

## Login window verified (2026-08-14)

With `python-pyqt6-webengine` installed, the **File → Log in to Poipiku…** path
was run for real (windowed, Wayland/NVIDIA, not offscreen): the dialog opens on
Poipiku's home page with its login buttons rendered, **Log in with Twitter**
follows `/LoginFormTwitter.jsp` → `api.twitter.com/oauth/authenticate` →
`api.x.com` → `x.com/i/flow/login`, `JSESSIONID` is captured, and the app exits
0. Also re-checked offscreen: closing the window during the startup session
check no longer aborts.

**Console noise is suppressed at both sources.** X's login page emits dozens of
CSP/FedCM/deprecation messages that Qt forwarded as `js: …`, and Chromium logs
TLS handshake failures from third-party assets at ERROR level. A `QuietPage`
subclass swallows `javaScriptConsoleMessage`, and `main()` sets
`QTWEBENGINE_CHROMIUM_FLAGS=--log-level=3` (via `setdefault`, so the env still
wins) before the `QApplication`. Walking all the way to `x.com/i/flow/login` now
prints nothing — including the `GBM is not supported … Fallback to Vulkan` line.

## Capturing cookies out of the login window

The dialog can only record cookies that *arrive* while it is open:
`QWebEngineCookieStore` cannot be enumerated, and `loadAllCookies()` does **not**
re-emit `cookieAdded` for cookies the profile restored from disk (verified — it
fires nothing, whether called before the page exists, before the load, or after
it). A restored `JSESSIONID` therefore went unseen and never made it into
`cookies.enc`.

So `LoginDialog.__init__` **deletes Poipiku's own cookies** (`JSESSIONID`,
`POIPIKU_LK`) from the store before loading anything. The site then issues a
fresh pair that the signal does see. `deleteCookie` needs a `QNetworkCookie`
built by hand — name, `poipiku.com`, path `/` — because there is nothing to
enumerate. Cookies for `x.com` are deliberately left alone so a remembered
Twitter login still saves a step.

`_on_cookie` also drops **empty values**: anonymous visitors are handed an empty
`POIPIKU_LK`, and storing it would overwrite a working login key with nothing.

## Exercised on a real logged-in session (2026-08-14)

Cesar completed the OAuth login, and `--check-login` reported the uid back, so
the captured cookies do authenticate. Against that session:

- **Original-resolution downloads**, end to end: a 25-image post came down at
  1342×1024 / 1500×1714 / 1400×1980 and 25.7 MB for 26 files, where the 640 px
  renders had been 200–600 KB each. A second run skipped all 25.
- **`@handle` resolution**, both logged in and anonymous, plus the not-found path.
- **`ShowIllustDetailF.jsp`** with every combination of `AD` (see the API table).

**Still not exercised:** follower-only unlocking (`-4` → images), which needs a
post from an account the logged-in user actually follows, and the `-5`/`-20`
paths.

---

## Packaging (AppImage)

`./build-appimage.fish` produces a **Type 2** `PoipikuDownload-x86_64.AppImage`
(~114 MB) plus its `.zsync`. PyInstaller bundles Python, PyQt6, requests and
cryptography, so the image needs nothing on the host.

- **Autoupdate** is the embedded `gh-releases-zsync|Tamalero|PoipikuDownload|latest|PoipikuDownload-x86_64.AppImage.zsync`.
  The **asset name on the release must match that last field exactly**, or every
  update check 404s. Both the `.AppImage` and the `.zsync` have to be uploaded.
- **QtWebEngine is excluded on purpose** — 194 MB by itself, against ~114 MB for
  everything else. `webengine_installed()` then returns False and the app points
  at the cookies.txt import, which is the designed fallback, not a break. If it
  is ever bundled, the `AA_ShareOpenGLContexts` rule above still applies.
- `AppRun` is **bash**, not fish: it runs on whoever downloads it. It also pins
  `QT_PLUGIN_PATH` into the bundle, because a stray value in the user's
  environment sends Qt to their system plugins and it crashes on load.
- `.gitignore` needs `!packaging/*.png` — the blanket `*.png` for downloaded art
  otherwise swallows the app icon and it silently never gets committed.

### Cutting a release (manual — there is no CI)

`VERSION` in `poipiku.py` is the single source of truth; the build script reads
it. Bump it, commit, then:

```bash
./build-appimage.fish
gh release create vX.Y.Z \
    PoipikuDownload-x86_64.AppImage PoipikuDownload-x86_64.AppImage.zsync \
    --title "Poipiku Downloader X.Y.Z" --notes-file <notes> --latest
```

**Both assets, every time, under exactly those names.** Autoupdate resolves
`releases/latest/download/PoipikuDownload-x86_64.AppImage.zsync`, so a renamed
or missing `.zsync` silently 404s every existing install's update check — the
app itself keeps working, so nothing reports the breakage. Confirm afterwards:

```bash
curl -sIL -o /dev/null -w '%{http_code}\n' \
  https://github.com/Tamalero/PoipikuDownload/releases/latest/download/PoipikuDownload-x86_64.AppImage.zsync
```

`--latest` matters too: the update string points at `latest`, so marking a
release as prerelease hides it from every updater.

## History

**2026-08-15 — published. History rewritten, v1.0.0 released.** The repo went
public as `github.com/Tamalero/PoipikuDownload`.

Before the push, the tree and **all** history were scrubbed: the only survivor
was the full-width password still quoted in this file's own account of the
2026-08-11 incident — the narrative reproduced the very string it reported as
removed. Both mentions were rewritten to describe the *shape* of the mistake
("written in full-width digits") without the value. History was then flattened
with the documented `checkout --orphan` → single commit → `branch -M` dance,
because both prior commits carried the string in `CLAUDE.md` **and**
`poipiku.py`. Verified afterwards with `git grep` across `git rev-list --all`,
not just the working tree.

Nothing had ever leaked: the repo had no remote until this point, and no
secret-bearing file (`cookies.enc`, `passwords.json`, `config.ini`) was ever
tracked — `git log --all --name-only` only ever lists the seven source files.

Also added: the AppImage packaging above, and `--all-posts` /
`--clean-placeholders` reaching the GUI.

**2026-08-14 — single-post downloads, and three bugs a full artist run
exposed.** A 139-post run finished but its log carried the evidence for all
three:

- **Gate notice graphics were being saved as art** — 16 files across the
  library, all in the `_01` slot (an R-18 roundel, a warning triangle, a
  follower star). See the gotcha above; the fix is a CDN-path test in
  `_parse_images`, not a size or magic-number check, because the bytes really
  are a valid image.
- **Every gated post silently kept 640 px**, because the placeholder made
  `_upgrade`'s count check fail. Fixed by the same filter, applied to
  `detail_images` too.
- **Signed URLs expire after 60 s**, so a 100-image post saved 46 files and
  logged 54 × `HTTP 403`. `download_post` now renews before the window lapses
  and retries once on a 403; re-verified end to end — the same post now comes
  down 100/100, 44.8 MB, no 403s.

Added alongside: **`download_single`** + `parse_post_ref`, so a post URL
(`/{uid}/{iid}.html`, the `IllustDetailPcV.jsp?ID=&TD=` form, or the bare
`<uid>/<iid>`) downloads just that submission. Detection is by target shape, so
the GUI list can mix artists and single posts freely; `--all-posts` forces the
whole gallery. `download_user` and `download_single` share `_process_post`, so
password handling and reporting cannot drift apart.

**2026-08-14 — GUI brought level with the CLI.** Every flag now has a control,
so the window is no longer the weaker of the two front ends. New: **Image
delay** (was hardcoded to `DEFAULT_IMAGE_DELAY` and unreachable), **"Post URLs
download the whole artist instead"** (`--all-posts`), and **Tools → Clean up
gate notice graphics…** with its own scan-then-apply dialog. `--redownload` and
`--flat` were already there as the inverses of "Skip files already on disk" and
"One subfolder per artist" — both relabelled and given tooltips naming the flag,
because the mapping was not obvious. All new settings persist in `config.ini`.

Also **`--clean-placeholders`**, for graphics saved by earlier runs. It matches
them by md5 (`PLACEHOLDER_HASHES`), moves them to the **Trash** via `gio trash`
(the workspace deletion rule — it raises rather than fall back to `rm`), and
renumbers each post's survivors down one. **The renumbering is the point:**
without it every affected post would sit one slot ahead of what a fresh run
writes, so skip-existing would keep the placeholder and skip the real image
forever. Verified on a copy: 20 files → placeholder trashed, old `_02` became
`_01` byte-for-byte, and a re-run then skipped all 19.

> `gio trash` fails on **tmpfs** — "Trashing on system internal mounts is not
> supported". That is why the first `--apply` test aborted; it was the test
> living in `/tmp`, not the code. Test it somewhere under `$HOME`.

**2026-08-14 — three claims in these notes were wrong, and the code believed
them.** Found by running a real logged-in session against a live artist:

- **"Originals need a logged-in session."** They never did. The old `_upgrade()`
  built an original URL by string surgery, got CloudFront's `403 MissingKey`,
  and reported it as a login problem — so every run silently settled for 640 px,
  logged in or not. Replaced with `ShowIllustDetailF.jsp`, which returns the
  signed set. First real originals: 1400×1980 where the fallback gave 640 px.
- **"`@handle` resolution needs a login."** `SearchUserByKeywordPcV.jsp` 404s for
  everyone; the surviving endpoint is the plain-`V` one. The error text blamed
  the session for what was a dead URL.
- **A one-shot probe cached the wrong answer for the whole run.** It probed the
  first post, which happened to be gated, and every later post inherited the
  verdict.

Also fixed alongside: WebP originals were saved as `.jpg` (neither the URL nor
the `Content-Type` says so — the bytes do), and the skip-existing check missed
them on later runs.

**2026-08-14 — a real password survived the scrub in full-width form.** A live
run logged an artist's actual post password, and it turned out to be the very
string used as the "full-width digits" example in `CLAUDE.md` and in
`_normalise_digits`' docstring — so the 2026-08-11 scrub had walked straight
past it. Both examples were replaced with `１２３４`. Cleared from history in the
2026-08-15 rewrite, before the repo ever had a remote, so it never left this
machine.

**2026-08-14 — GUI log rendered its own escaping.** `QTextEdit.append()` decides
for itself whether a string is HTML; a plain line escaped with `html.escape`
failed that guess and displayed `&#x27;` literally. Log lines are now inserted
through a `QTextCursor` with a `QTextCharFormat` for colour, so nothing is
markup and indentation survives.

**2026-08-14 — moved out of `BlueSkyDownload/`** to its own folder beside the
other downloaders. Repo, history and reflog came over intact; BlueSkyDownload
never tracked these files, so nothing was left behind. `run-gui.fish` resolves
its own directory, so no path needed changing.

**2026-08-14 — and it came back.** The folder was found nested under
`BlueSkyDownload/` again and was moved back out to
`MediaWebsites/Poipiku.com/`. It has now regressed once, so if a session finds
it nested again, **move it, do not adopt the nesting.** Two things make the
regression cheap to undo and easy to miss: BlueSkyDownload still does not track
any of these files (it shows only as an untracked `?? Poipiku.com/`, so `git
status` there looks unremarkable), and both paths are on the same filesystem, so
the fix is an atomic `mv` — no copy, no delete, history and reflog untouched.
Verify after any such move with `git rev-parse HEAD`, `git status --porcelain`,
`git config user.email` and `git fsck`.

**2026-08-14 — the login window was unusable; three separate bugs.** Reported as
"installed `python-pyqt6-webengine` but the GUI still says it's missing":

- **The ImportError lie.** `LoginDialog.__init__` imports QtWebEngine lazily —
  i.e. after `QApplication` exists — which Qt rejects with
  `ImportError: QtWebEngineWidgets must be imported or Qt.AA_ShareOpenGLContexts
  must be set before a QCoreApplication instance is created`. `_open_login`
  caught `ImportError` and showed the "not installed" hint, so a correctly
  installed package reported as missing. Fixed by setting
  `AA_ShareOpenGLContexts` in `main()` before the `QApplication`, and by asking
  `importlib.util.find_spec` — not a caught exception — whether the package is
  there. A surviving `ImportError` is now reported verbatim.
- **A crash one cookie later.** `_on_cookie` did
  `bytes(cookie.domain()).decode(...)`, but PyQt6's `QNetworkCookie.domain()`
  returns `str` (only `name()`/`value()` are `QByteArray`), so it raised
  `TypeError` inside a slot — which Qt turns into an abort. The login page sets
  `JSESSIONID` immediately, so the app died on opening the window, silently, with
  no traceback. `_text()` now normalises both types.
- **Abort on close during the startup check.** `closeEvent` waited for the
  download worker but not `LoginChecker`, and destroying a running `QThread`
  aborts. Now waits for both.

**2026-08-14 — the login window pointed at a URL that does not exist.** With the
three bugs above fixed, the window opened on a blank white page showing
`{"result":-1}`: `LoginFormV.jsp` was invented, not observed. Replaced with the
site's real entry points — the home page, plus a **Log in with Twitter** button
that goes to `/LoginFormTwitter.jsp` — now `pk.LOGIN_START_URL` and
`pk.LOGIN_TWITTER_URL`, so the library owns the site knowledge. Fixing the URL
exposed two more: a restored `JSESSIONID` was never captured (the store cannot
be enumerated), and the empty `POIPIKU_LK` handed to anonymous visitors would
have overwritten a good login key. See the cookie-capture section above.

**2026-08-10 — initial build.** Reverse-engineered the site's
private API from `common-136.js`, then built `poipiku.py` + `gui.py`:
listing pagination, post parsing, `ShowAppendFileF.jsp` expansion, password
extraction (JP + EN, full-width digits, particle stripping), the `PasswordBook`,
the `locked_<uid>.json` round trip, encrypted cookie storage, the QtWebEngine
login window with a cookies.txt fallback, and the 5 s crawl delay.

**2026-08-10 — fixes**, all found by running against the live site:

- `unlock()` originally gated password attempts on the parsed `Password` CSS
  class, so a post that was password-gated but marked only `R15 Follower` never
  had its description-derived password tried at all. Now driven by the server's
  `-2`.
- `list_posts` reported 94 posts for a 47-post page: the de-dup comprehension
  tested `seen` without updating it, so each thumbnail's two links both passed.
- The artist subfolder was chosen at `index == 1`, so a failed first fetch
  scattered files into the output root.
- `tw_friendship` was compared as a string (worked only by ASCII accident).
- `extract_passwords` returned the particle `は` as a candidate for
  `パスワードは1234`.
- A malformed f-string in the CLI's session banner.

**2026-08-11 — scrubbed for publication, history rewritten.** The docs and the
GUI placeholder named the real artist used during development (numeric id,
display name, `@handle`, five post ids and their password). All of it was
replaced with placeholders, `README.md` was rewritten as general instructions
only, and the identifiers were removed from the technical notes without losing
the findings.

Because all three commits carried those identifiers in their blobs, **the
history was rewritten**: `git checkout --orphan` → single fresh commit →
`git branch -M`. The old commits are unreachable but not gc'd, so they remain
recoverable from the reflog and are *not* pushed (push only sends reachable
objects). If they should be destroyed for good:
`git reflog expire --expire=now --all && git gc --prune=now` — irreversible,
left as Cesar's call.

**2026-08-11 — author identity.** Amended to
`Cesar Rodriguez <tamalero@gmail.com>` with `--amend --reset-author` (which sets
committer as well as author — forges display both) and pinned via repo-local
`git config`. The previous work address is gone from the tree and the history.

Note the repo was flattened to a **single commit** here, and again on
2026-08-15; the per-change detail above therefore lives only in this file, which
is why it is written out rather than left to `git log`. **Now that the repo is
public, ordinary commits accumulate normally** — no further flattening is
planned, or possible without a force-push to a published branch.

`--limit` / **Max posts** was added during testing and kept — it is genuinely
useful for sampling a large artist without a full run.
