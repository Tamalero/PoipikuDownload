# Poipiku Downloader

Downloads every image from a [Poipiku](https://poipiku.com) artist's page —
including the multi-image galleries hidden behind **"すべて表示 / show all (+N images)"**
and behind **viewing passwords**.

Two entry points, one shared library:

| File | What it is |
|---|---|
| `poipiku.py` | Core library **and** command-line tool |
| `gui.py` | PyQt6 desktop app (login window, queue, progress, preview) |

---

## Why it needs a login

Poipiku has **no username + password login** for Twitter-linked accounts — it is
OAuth only. So the tool works from **session cookies**, obtained either through
the app's built-in login window or from a `cookies.txt` export.

Without a session you can still download public posts at full resolution, and
`@handle` targets still resolve. What you lose is:

- **follower-only posts** — the server reports that the account must be linked

---

## Install

### AppImage (no dependencies)

Grab `PoipikuDownload-x86_64.AppImage` from the
[latest release](../../releases/latest), make it executable, run it:

```bash
chmod +x PoipikuDownload-x86_64.AppImage
./PoipikuDownload-x86_64.AppImage              # GUI
./PoipikuDownload-x86_64.AppImage --cli --help # command-line tool
```

It is a self-contained Type 2 AppImage — Python, PyQt6 and every dependency are
inside it, so nothing needs installing.

**It updates itself.** The image carries `gh-releases-zsync` update information
pointing at this repo's latest release, so
[AppImageUpdate](https://github.com/AppImage/AppImageUpdate) or any AppImage
manager will find new versions and fetch **only the changed blocks** rather than
the whole 114 MB:

```bash
AppImageUpdate ./PoipikuDownload-x86_64.AppImage
```

> The AppImage deliberately leaves out **QtWebEngine**, which is ~194 MB on its
> own — more than the rest of the application put together. That only affects
> the built-in login window; use **File → Import cookies.txt…** instead, or run
> from source with `python-pyqt6-webengine` installed.

### From source

Arch / CachyOS:

```bash
sudo pacman -S python-requests python-pyqt6 python-cryptography
sudo pacman -S python-pyqt6-webengine     # optional: enables the built-in login window
```

`python-pyqt6-webengine` is only needed for the in-app login window. Without it
everything else still works — use **File → Import cookies.txt…** instead.

Other distributions: `pip install -r requirements.txt`.

### Building the AppImage yourself

Needs `pyinstaller`, `appimagetool` and `zsyncmake`:

```fish
./build-appimage.fish
```

---

## Usage

### GUI

```bash
./run-gui.fish        # or: python gui.py
```

1. **File → Log in to Poipiku…** — the embedded browser opens Poipiku's home
   page. Press **Log in with Twitter** (or the site's own login button), sign in
   as usual, then press **Done** once you land back on Poipiku. The resulting
   cookies are encrypted and stored.
2. Paste one or more targets into the list, one per line — user id, profile URL
   or `@handle` for a whole gallery, or a **post URL** for a single submission.
   The two can be mixed freely in the same run.
3. **Start**.

Everything the CLI can do is in the window; the flags map like this:

| GUI | CLI |
|---|---|
| Listing pages / Tag filter / Max posts | `--pages` / `--tag` / `--limit` |
| Request delay (fixed or variable) | `--delay-min` / `--delay-max` |
| Image delay | pause between CDN image fetches |
| Download original resolution | off = `--no-original` |
| Skip files already on disk | off = `--redownload` |
| One subfolder per artist | off = `--flat` |
| Post URLs download the whole artist instead | `--all-posts` |
| Passwords → Always try / Ask me / Add / Load `locked_*.json` / Forget | `--password` / `--ask` / `--remember` / `--locked-file` / `--forget` |
| File → Log in / Import cookies.txt / Log out | `--cookies` / `--logout` |
| **Tools → Clean up gate notice graphics…** | `--clean-placeholders` (+ `--apply`) |

Settings are remembered between runs in `config.ini`.

### CLI

A target is either a **whole gallery** (numeric user id, profile URL, or
`@handle`) or a **single submission** (a post URL). Which one is meant is read
off the target itself, so no extra flag is needed.

```bash
# everything from one artist
python poipiku.py <user-id>
python poipiku.py https://poipiku.com/<user-id>/

# just one submission
python poipiku.py https://poipiku.com/<user-id>/<post-id>.html
python poipiku.py <user-id>/<post-id>                    # same thing, shorthand

# a post URL, but download the artist's whole gallery anyway
python poipiku.py https://poipiku.com/<user-id>/<post-id>.html --all-posts

# choose where it lands
python poipiku.py <user-id> -o ~/Pictures/Poipiku

# scoped runs
python poipiku.py <user-id> --pages 1 --limit 5   # quick sample
python poipiku.py <user-id> --tag <tag>           # only posts with that tag
python poipiku.py <user-id> --flat --redownload   # no subfolder, refetch everything

# passwords
python poipiku.py <user-id> --ask                 # prompt when a post can't be unlocked
python poipiku.py <user-id> --password <pw>       # extra candidate for this run
python poipiku.py --remember <pw>                 # add to the permanent global list
python poipiku.py --forget                        # wipe the remembered passwords

# session
python poipiku.py --cookies /path/to/cookies.txt
python poipiku.py --check-login                   # exit status 0 = logged in
python poipiku.py --logout
```

`python poipiku.py --help` lists every option.

---

## How the password unlocking works

Poipiku's "show all" button is an AJAX call that answers with a numeric result
code — success (plus the number of extra images), wrong password, login
required, follower requirement unmet, or retweet required. The tool reads that
code and reacts accordingly.

The unlock ladder, in order:

1. **No password.** Most posts need none. The server's "wrong password" answer —
   not anything in the page markup — is what decides that a password is wanted.
   Some password-gated posts don't carry the `Password` CSS class at all, so
   trusting the markup would silently skip them.
2. **Remembered passwords** for that exact post, then that artist, then the
   global list.
3. **Passwords parsed from the description.** Handles the common plain-text
   forms in both English and Japanese — `pass 1234`, `パスワードは1234`,
   `合言葉：さくら`, `pw: abcdef` — including full-width digits and bare digit
   runs. Japanese particles are stripped, so `パスワードは1234` yields `1234`
   rather than the particle.
4. **Extra passwords** supplied for the run.

Attempts are capped at 12 per post so a chatty description can't turn into a
guessing spree.

### Passwords that are puzzles

Plenty of passwords are *not* written down anywhere — they're riddles ("the
password is this character's birthday"), keywords from elsewhere, or shared
across a whole series. Nothing can guess those, so the tool makes solving one
**once** permanent:

- **`--ask` / "Ask me when a post can't be unlocked"** prompts you, showing the
  post's description and a link to it.
- Every password that *works* is written to `passwords.json` — against that
  exact post, and into a per-artist pool that is retried first on every later
  post by the same artist. Artists reuse passwords constantly, so one answer
  often unlocks a whole run.
- Anything still locked at the end is written to **`locked_<user-id>.json`** in
  the output folder, carrying each post's URL and full description. Fill in the
  `password` fields at your leisure, then:

  ```bash
  python poipiku.py <user-id> --locked-file /path/to/locked_<user-id>.json
  ```

  In the GUI: **Passwords → Load a locked_\*.json…**

### Retweet-gated posts are never unlocked automatically

Some posts require a retweet before the images are shown. Doing that would
**post to your Twitter account**, so the tool never does it — it reports the
post and moves on.

---

## Output

```
<output folder>/<artist>/<artist>_<post-id>_<nn>.jpg
```

Poipiku doesn't expose post dates publicly, but post ids increase over time, so
filenames sort chronologically. Files already on disk are skipped unless you
pass `--redownload`.

### Gate notice graphics are not saved

A gated post doesn't hide its cover image — it *replaces* it with a flat notice
graphic (an R-18 roundel, a warning triangle, a "poipiku favorite" star). Those
are real image files of a normal size, so an early version happily saved them as
image `_01` of the post. They are now recognised by their CDN path and dropped.

If you have graphics like that from an earlier run, clear them up with:

```bash
python poipiku.py --clean-placeholders -o ~/Pictures/Poipiku            # list them
python poipiku.py --clean-placeholders -o ~/Pictures/Poipiku --apply    # act
```

or in the GUI, **Tools → Clean up gate notice graphics…**, which scans first and
shows exactly what it found before anything is touched.

It identifies them by content, **moves them to the Trash** (never deletes), and
renumbers the rest of each post down one so the numbering matches what a fresh
run produces — otherwise every affected post would look out of date and be
downloaded all over again.

---

## Rate limiting

`poipiku.com/robots.txt` asks for `Crawl-delay: 5`, so **the default is a
randomised 5–7 seconds between page requests** (images fetch faster, 0.5 s
apart). Please leave it there — one artist is a few hundred requests either way,
and the site is small.

Poipiku pages carry the notice **「AI学習禁止・無断転載禁止」** — *no AI
training, no unauthorised reposting*. Honour it: this is for reading art you
already have access to, offline.

---

## Config

Everything lives in `~/.config/poipikudownload/`:

| File | Contents |
|---|---|
| `cookies.enc` | Session cookies, Fernet-encrypted (mode 600) |
| `secret.key` | Encryption key (mode 600) |
| `passwords.json` | Remembered passwords, per post / per artist / global |
| `config.ini` | Last-used GUI settings |
| `webengine/` | Login window's browser profile |

`--logout` clears the session; `--forget` clears the password book. None of
these files are ever committed — see `.gitignore`.
