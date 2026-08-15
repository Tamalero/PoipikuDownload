#!/usr/bin/env python3
"""
Poipiku downloader — core library + CLI.

Downloads all images from a Poipiku artist's page, including posts that are
hidden behind:
  * a viewing password (usually written in plain text in the post description)
  * follower-only / login-only gates (needs a logged-in session)

Poipiku has no username+password login for Twitter-linked accounts — auth is
OAuth only — so this tool works from session cookies. Get them either with the
GUI's built-in login window (gui.py) or by importing a cookies.txt export.

All functions here are importable; the CLI lives in the __main__ block.
"""

from __future__ import annotations

import argparse
import configparser
import hashlib
import html
import json
import os
import random
import re
import shutil
import subprocess
import sys
import time
import unicodedata
from dataclasses import dataclass, field
from http.cookiejar import Cookie, MozillaCookieJar
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import requests

VERSION = "1.0.0"

BASE = "https://poipiku.com"
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)

CONFIG_DIR = Path(
    os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")
) / "poipikudownload"
CONFIG_FILE = CONFIG_DIR / "config.ini"
KEY_FILE = CONFIG_DIR / "secret.key"
COOKIE_FILE = CONFIG_DIR / "cookies.enc"
PASSWORD_BOOK_FILE = CONFIG_DIR / "passwords.json"

DEFAULT_DOWNLOAD_DIR = Path.home() / "Pictures" / "Poipiku"

# Where the GUI's login window starts. The site's own login buttons POST to
# LoginFormTwitter.jsp, but a plain GET works too: it answers 302 to
# api.twitter.com/oauth/authenticate and seeds JSESSIONID + POIPIKU_LK.
# The home page is the safer landing spot — it offers both the Twitter and the
# Facebook button — so the dialog opens there and links to the Twitter one.
# (There is no LoginFormV.jsp; that path answers {"result":-1}.)
LOGIN_START_URL = BASE + "/"
LOGIN_TWITTER_URL = BASE + "/LoginFormTwitter.jsp"

# poipiku.com/robots.txt asks for Crawl-delay: 5 — that is the default here.
DEFAULT_DELAY_MIN = 5.0
DEFAULT_DELAY_MAX = 7.0
DEFAULT_IMAGE_DELAY = 0.5

# CloudFront signs the original-resolution URLs for exactly 60 seconds
# (measured: Expires - now == 60 on every response). A post with more images
# than fit in that window has to be re-signed part-way through, or the rest
# come back 403. The margin is what is left as slack for the last transfer.
SIGNATURE_TTL = 60.0
SIGNATURE_MARGIN = 15.0

# ---------------------------------------------------------------------------
# ShowAppendFileF.jsp result codes (from poipiku's own common.js)
# ---------------------------------------------------------------------------
R_OK = 0            # >= 0 means success; the number is how many extra files exist
R_WRONG_PASSWORD = -2
R_NEED_LOGIN = -4   # "link your Poipiku and Twitter accounts"
R_FOLLOWER_LIMIT = -5
R_NEED_RETWEET = -20

RESULT_MEANING = {
    -1: "content unavailable",
    -2: "wrong password",
    -4: "login required (Twitter-linked session)",
    -5: "Twitter follower requirement not met",
    -20: "requires a retweet to unlock",
}

# Gate markers Poipiku puts in the IllustItem class attribute.
GATE_CLASSES = (
    "R15", "R18", "R18G", "Password", "Login",
    "Follower", "TFollower", "TFollow", "TEach", "TList", "TRT",
)

# Gated posts do not hide their cover — they *replace* it with one of a handful
# of flat notice graphics (an R-18 roundel, a warning triangle, a "poipiku
# favorite" star). Those are served from the CDN's shared /img/ folder, whereas
# real art always lives under a zero-padded user folder, e.g.
# cdn.poipiku.com/001234567/012345678_xxxxxxxxx.jpeg_640.jpg. The path is the
# only thing that distinguishes them: they arrive as ordinary <img> tags, with
# a normal size and a real JPEG/PNG body, so nothing downstream can tell.
_PLACEHOLDER_RE = re.compile(r"^https?://[^/]*poipiku\.com/img/", re.I)


def is_placeholder(url: str) -> bool:
    """True for a gate notice graphic (R-18 / warning / favorite), not real art."""
    return bool(_PLACEHOLDER_RE.match(url))


# md5 of each notice graphic, both the raw PNG and the `_640.jpg` render the
# post page serves. Hashes, not URLs, because this identifies files already on
# disk from a run that saved them before they were filtered out — by then the
# source URL is gone. They are static site assets and do not change; an
# unrecognised one simply is not cleaned up, which is the safe direction.
PLACEHOLDER_HASHES = {
    "2710c037e02a305e01f2d7ea0a9360e6": "R-18.png_640.jpg",
    "b2860f483dd340e9d1faaba4583bd4ce": "R-18.png",
    "0aaf43df1baa15a821358c53f4235f89": "warning.png_640.jpg",
    "465d95f43090caf5ca4e6dd7505e9914": "warning.png",
    "6d359375ab33aa44b80f8fe819ab850a": "publish_follower.png",
    "b03f645f6edc56a24daf7b74f6434232": "publish_login.png_640.jpg",
    "502354636773e9e2af51f2a4c27317e6": "publish_login.png",
}

# No notice graphic is anywhere near this big; skipping larger files keeps the
# scan from hashing a whole gallery of real art.
_PLACEHOLDER_MAX_BYTES = 200_000

IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".gif", ".webp")


# ===========================================================================
# Config + encrypted cookie storage
# ===========================================================================

def _get_or_create_key() -> bytes:
    """Return the Fernet key, generating a 0600 key file on first use."""
    from cryptography.fernet import Fernet

    if KEY_FILE.exists():
        return KEY_FILE.read_bytes()
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    key = Fernet.generate_key()
    KEY_FILE.write_bytes(key)
    try:
        KEY_FILE.chmod(0o600)
    except OSError:
        pass
    return key


def save_cookies(cookies: dict) -> None:
    """Encrypt and store a {name: value} cookie dict."""
    from cryptography.fernet import Fernet

    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    token = Fernet(_get_or_create_key()).encrypt(json.dumps(cookies).encode())
    COOKIE_FILE.write_bytes(token)
    try:
        COOKIE_FILE.chmod(0o600)
    except OSError:
        pass


def load_cookies() -> dict:
    """Load and decrypt the stored cookie dict; {} if absent or unreadable."""
    from cryptography.fernet import Fernet, InvalidToken

    if not COOKIE_FILE.exists():
        return {}
    try:
        raw = Fernet(_get_or_create_key()).decrypt(COOKIE_FILE.read_bytes())
        return json.loads(raw.decode())
    except (InvalidToken, ValueError, OSError):
        return {}


def clear_cookies() -> None:
    """Forget the stored session (logout)."""
    try:
        COOKIE_FILE.unlink()
    except FileNotFoundError:
        pass


def cookies_from_txt(path: str | Path) -> dict:
    """Read a Netscape-format cookies.txt and return poipiku.com cookies."""
    jar = MozillaCookieJar()
    # Browser exports frequently carry session cookies with expiry 0, which
    # MozillaCookieJar silently drops unless we ask it to keep them.
    jar.load(str(path), ignore_discard=True, ignore_expires=True)
    return {
        c.name: c.value
        for c in jar
        if c.domain and "poipiku.com" in c.domain
    }


def load_config() -> configparser.ConfigParser:
    cfg = configparser.ConfigParser(interpolation=None)
    if CONFIG_FILE.exists():
        cfg.read(CONFIG_FILE, encoding="utf-8")
    return cfg


def save_settings(section: str, values: dict) -> None:
    """Read-modify-write one config section so sections never clobber each other."""
    cfg = load_config()
    if not cfg.has_section(section):
        cfg.add_section(section)
    for k, v in values.items():
        cfg.set(section, k, str(v))
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    with open(CONFIG_FILE, "w", encoding="utf-8") as fh:
        cfg.write(fh)


# ===========================================================================
# Password extraction
# ===========================================================================

_PW_LABEL = (
    r"(?:pass\s*(?:word|code)?|p\.?w\.?|パス(?:ワード)?|ぱす(?:わーど)?"
    r"|合言葉|あいことば|キーワード|暗証番号|閲覧パス|鍵)"
)
# Separators/particles that can sit between the label and the value.
_PW_SEP = r"(?:[\s:：=＝＞>»→\-‐―ー・\[\]「」『』【】（）()]|は|が|の|って)*"
_PW_VALUE = r"([0-9A-Za-z０-９Ａ-Ｚａ-ｚ][0-9A-Za-z０-９Ａ-Ｚａ-ｚ_\-]{0,15})"

_PW_LABELLED = re.compile(_PW_LABEL + _PW_SEP + _PW_VALUE, re.IGNORECASE)
# Japanese-word passwords, e.g. "合言葉：さくら"
_PW_LABELLED_JP = re.compile(
    _PW_LABEL + _PW_SEP + r"([ぁ-んァ-ヴ一-龥ー]{1,12})", re.IGNORECASE
)
_PW_BARE_DIGITS = re.compile(r"(?<![0-9A-Za-z])([0-9]{2,8})(?![0-9A-Za-z])")


# Grammatical particles that trail a label ("パスワードは…") and would
# otherwise be picked up as the password itself.
_PARTICLES = ("は", "が", "の", "を", "に", "で", "と", "って", "です", "だよ", "ですよ")


def _normalize(value: str) -> str:
    """Full-width → half-width (artists often type １２３４)."""
    return unicodedata.normalize("NFKC", value).strip()


def _strip_particles(value: str) -> str:
    """Drop a leading particle the label regex may have swallowed."""
    for particle in sorted(_PARTICLES, key=len, reverse=True):
        if value.startswith(particle) and len(value) > len(particle):
            return value[len(particle):]
    return value


def extract_passwords(description: str, extra: list[str] | None = None) -> list[str]:
    """
    Guess viewing-password candidates from a post description.

    Returns an ordered, de-duplicated candidate list: explicitly labelled
    values first ("pass 1234"), then bare digit runs, then any user-supplied
    extras. Both the raw and NFKC-normalized spelling of each hit is kept.
    """
    candidates: list[str] = []

    def add(value: str) -> None:
        value = _strip_particles(value.strip())
        if not value or value in _PARTICLES:
            return
        for form in (value, _normalize(value)):
            if form and form not in candidates:
                candidates.append(form)

    text = description or ""
    for pattern in (_PW_LABELLED, _PW_LABELLED_JP):
        for m in pattern.finditer(text):
            add(m.group(1))
    for m in _PW_BARE_DIGITS.finditer(text):
        add(m.group(1))
    for value in (extra or []):
        add(value)

    return candidates


class PasswordBook:
    """
    Remembered passwords, so a puzzle only ever has to be solved once.

    Many Poipiku passwords are not written in the description at all — they
    are riddles ("the password is this character's birthday"), keywords from
    the artist's Twitter, or shared across a whole series of posts. Nothing
    can guess those, so instead every password that *works* is written down:
    exact post hits, plus a per-artist pool that is retried on every later
    post by the same artist, plus a global pool.
    """

    def __init__(self, path: Path = PASSWORD_BOOK_FILE):
        self.path = Path(path)
        self.by_post: dict[str, str] = {}
        self.by_artist: dict[str, list[str]] = {}
        self.global_list: list[str] = []
        self.load()

    def load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        self.by_post = dict(data.get("by_post", {}))
        self.by_artist = {k: list(v) for k, v in data.get("by_artist", {}).items()}
        self.global_list = list(data.get("global", []))

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(
                {
                    "by_post": self.by_post,
                    "by_artist": self.by_artist,
                    "global": self.global_list,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

    def candidates(self, uid: str, iid: str) -> list[str]:
        """Known passwords for a post, most specific first."""
        out: list[str] = []
        exact = self.by_post.get(f"{uid}/{iid}")
        if exact:
            out.append(exact)
        for pw in self.by_artist.get(str(uid), []) + self.global_list:
            if pw not in out:
                out.append(pw)
        return out

    def remember(self, uid: str, iid: str, password: str) -> None:
        if not password:
            return
        self.by_post[f"{uid}/{iid}"] = password
        pool = self.by_artist.setdefault(str(uid), [])
        if password in pool:
            # Keep the most recently useful password first — artists tend to
            # reuse the same one across a run of posts.
            pool.remove(password)
        pool.insert(0, password)
        self.save()

    def add_global(self, password: str) -> None:
        if password and password not in self.global_list:
            self.global_list.append(password)
            self.save()


# ===========================================================================
# Data model
# ===========================================================================

@dataclass
class Post:
    uid: str
    iid: str
    artist: str = ""
    description: str = ""
    tags: list[str] = field(default_factory=list)
    gates: list[str] = field(default_factory=list)
    mode: int = 0                       # the MD argument of ShowAppendFile()
    # (image_url, sub_id) pairs already visible on the post page
    visible: list[tuple[str, str]] = field(default_factory=list)

    @property
    def url(self) -> str:
        return f"{BASE}/{self.uid}/{self.iid}.html"

    @property
    def needs_password(self) -> bool:
        return "Password" in self.gates


@dataclass
class PostResult:
    post: Post
    images: list[str] = field(default_factory=list)
    password: str | None = None
    result_num: int = 0
    blocked: str | None = None          # human-readable reason, None if fine
    # True once `images` holds CloudFront-signed originals rather than the
    # 640px display URLs. Those signatures expire, hence the timestamp.
    signed: bool = False
    signed_at: float = 0.0


# ===========================================================================
# Client
# ===========================================================================

class Poipiku:
    """A rate-limited, optionally logged-in Poipiku client."""

    def __init__(
        self,
        cookies: dict | None = None,
        delay_min: float = DEFAULT_DELAY_MIN,
        delay_max: float = DEFAULT_DELAY_MAX,
        image_delay: float = DEFAULT_IMAGE_DELAY,
        log_fn=print,
        prefer_original: bool = True,
        book: "PasswordBook | None" = None,
        ask_fn=None,
    ):
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": USER_AGENT,
            "Accept-Language": "ja,en-US;q=0.8,en;q=0.7",
        })
        for name, value in (cookies or load_cookies()).items():
            self.session.cookies.set(name, value, domain="poipiku.com", path="/")

        self.delay_min = delay_min
        self.delay_max = delay_max
        self.image_delay = image_delay
        self.log = log_fn
        self.prefer_original = prefer_original
        self.book = book if book is not None else PasswordBook()
        # ask_fn(post, tried) -> password | None. Called only when every known
        # candidate fails, i.e. the password is a puzzle a human must solve.
        self.ask_fn = ask_fn

        self._last_request = 0.0
        # Tri-state: None = nothing said yet, True/False = last thing announced.
        # Only there to keep the originals notice from repeating every post.
        self._originals_ok: bool | None = None
        # Twitter-friendship cache keyed by uid, mirroring the site's own JS.
        self._twf: dict[str, str] = {}

    # -- plumbing ----------------------------------------------------------

    def _throttle(self) -> None:
        wait = random.uniform(self.delay_min, self.delay_max)
        elapsed = time.monotonic() - self._last_request
        if elapsed < wait:
            time.sleep(wait - elapsed)
        self._last_request = time.monotonic()

    def _get(self, url: str, **kw) -> requests.Response:
        self._throttle()
        return self.session.get(url, timeout=30, **kw)

    def _post(self, path: str, data: dict, referer: str) -> requests.Response:
        self._throttle()
        return self.session.post(
            BASE + path,
            data=data,
            timeout=30,
            headers={"Referer": referer, "X-Requested-With": "XMLHttpRequest"},
        )

    def cookie_dict(self) -> dict:
        return {c.name: c.value for c in self.session.cookies}

    # -- session state -----------------------------------------------------

    def login_state(self) -> tuple[bool, str]:
        """
        Return (logged_in, display_name).

        The logged-out header renders the Twitter/Facebook login forms; a
        logged-in one renders the My Box link with a real user id instead.
        """
        try:
            r = self._get(f"{BASE}/MyHomePcV.jsp", allow_redirects=True)
        except requests.RequestException as exc:
            self.log(f"Could not reach Poipiku: {exc}")
            return False, ""

        body = r.text
        if "LoginFormTwitter.jsp" in body and "MyIllustListPcV.jsp?ID=-1" in body:
            return False, ""
        m = re.search(r'href="/MyIllustListPcV\.jsp\?ID=(\d+)"', body)
        if m:
            return True, m.group(1)
        m = re.search(r'class="UserInfoName"[^>]*>([^<]+)<', body)
        if m:
            return True, html.unescape(m.group(1)).strip()
        return ("LoginFormTwitter.jsp" not in body), ""

    # -- target resolution -------------------------------------------------

    def resolve_target(self, target: str) -> str:
        """
        Turn a user reference into a numeric Poipiku user id.

        Accepts a numeric id, a profile URL, a post URL, or an @handle.
        Handle lookup goes through Poipiku's user search, which works
        anonymously — despite what an earlier version of this claimed.
        """
        target = target.strip()
        if target.isdigit():
            return target

        if target.startswith("http"):
            path = urlparse(target).path
            m = re.match(r"/(\d+)(?:/|$)", path)
            if m:
                return m.group(1)
            m = re.search(r"[?&]ID=(\d+)", target)
            if m:
                return m.group(1)
            raise ValueError(f"No user id in URL: {target}")

        handle = target.lstrip("@")
        # Not the PcV variant the rest of the site uses — that one 404s for user
        # search, logged in or not. This plain-V page is what still answers, and
        # it takes the keyword with or without its @.
        r = self._get(
            f"{BASE}/SearchUserByKeywordV.jsp",
            params={"KWD": "@" + handle},
            allow_redirects=True,
        )
        ids = re.findall(r'href="/IllustList\w*\.jsp\?ID=(\d+)"', r.text)
        ids += re.findall(r'href="/(\d{3,})/"', r.text)
        if ids:
            return ids[0]
        raise ValueError(
            f"Could not resolve @{handle} — no Poipiku user by that name. "
            f"Use the numeric id or the profile URL instead."
        )

    # -- listing -----------------------------------------------------------

    def list_posts(
        self,
        uid: str,
        max_pages: int = 0,
        tag: str = "",
        cancel_fn=None,
        progress_fn=None,
    ) -> list[str]:
        """
        Return every post id for a user, oldest page last.

        `max_pages` of 0 means "until an empty page". `tag` maps to the site's
        own per-artist tag filter (KWD).
        """
        post_ids: list[str] = []
        seen: set[str] = set()
        page = 0
        while True:
            if cancel_fn and cancel_fn():
                break
            if max_pages and page >= max_pages:
                break

            params = {"ID": uid, "PG": page}
            if tag:
                params["KWD"] = tag
            r = self._get(f"{BASE}/IllustListPcV.jsp", params=params)
            if r.status_code != 200:
                self.log(f"Listing page {page + 1} returned HTTP {r.status_code}")
                break

            # Each thumbnail links to its post twice (caption + image), so
            # de-duplicate as we go rather than after the fact.
            fresh: list[str] = []
            for pid in re.findall(rf'href="/{uid}/(\d+)\.html"', r.text):
                if pid not in seen:
                    seen.add(pid)
                    fresh.append(pid)
            if not fresh:
                break
            post_ids.extend(fresh)

            self.log(f"Page {page + 1}: {len(fresh)} posts (total {len(post_ids)})")
            if progress_fn:
                progress_fn(page + 1, len(post_ids))
            page += 1

        return post_ids

    # -- single post -------------------------------------------------------

    def fetch_post(self, uid: str, iid: str) -> Post:
        """Load a post page and pull out its description, gates and thumbnails."""
        r = self._get(f"{BASE}/{uid}/{iid}.html")
        r.raise_for_status()
        body = r.text
        post = Post(uid=uid, iid=iid)

        m = re.search(rf'id="IllustItem_{iid}"', body)
        block = body
        if m:
            # Narrow to this post's own markup — a page also lists sibling works.
            start = body.rfind('<div class="IllustItem', 0, m.start())
            if start != -1:
                block = body[start:start + 200000]

        m = re.search(r'<div class="IllustItem\s+([^"]*)"', block)
        if m:
            post.gates = [c for c in m.group(1).split() if c in GATE_CLASSES]

        m = re.search(
            rf'id="IllustItemDesc_{iid}"[^>]*>(.*?)</h1>', block, re.S
        )
        if m:
            post.description = _html_to_text(m.group(1))

        post.tags = [
            html.unescape(t)
            for t in re.findall(r'<div class="TagName">([^<]*)</div>', block)
        ]

        m = re.search(r'class="IllustItemUserName"><a[^>]*>([^<]+)<', block)
        if m:
            post.artist = html.unescape(m.group(1)).strip()

        m = re.search(rf'ShowAppendFile\(\s*{uid}\s*,\s*{iid}\s*,\s*(-?\d+)', block)
        if m:
            post.mode = int(m.group(1))

        post.visible = _parse_images(block)
        return post

    def expand(self, post: Post, password: str = "") -> tuple[int, list[tuple[str, str]]]:
        """
        Call ShowAppendFileF.jsp — the endpoint behind "show all (+N images)".

        Returns (result_num, [(image_url, sub_id), ...]). result_num >= 0 means
        success; negatives are the gate codes in RESULT_MEANING.
        """
        data = {
            "UID": post.uid,
            "IID": post.iid,
            "PAS": password,
            "MD": post.mode,
            "TWF": self._twf.get(post.uid, "-1"),
        }
        r = self._post("/f/ShowAppendFileF.jsp", data, referer=post.url)
        try:
            payload = json.loads(r.text.strip())
        except json.JSONDecodeError:
            self.log(f"  Unreadable response for {post.iid} (HTTP {r.status_code})")
            return -1, []

        try:
            friendship = int(payload.get("tw_friendship", -1))
        except (TypeError, ValueError):
            friendship = -1
        if friendship >= 0:
            self._twf[post.uid] = str(friendship)

        num = int(payload.get("result_num", -1))
        if num < 0:
            return num, []
        return num, _parse_images(payload.get("html", ""))

    def unlock(self, post: Post, extra_passwords: list[str] | None = None) -> PostResult:
        """
        Get every image for a post, unlocking it if it is password-gated.

        Candidates are tried in order of likelihood: no password at all, then
        passwords already known to work for this post/artist, then anything
        parsed out of the description, then caller-supplied extras. If they all
        fail and an ask_fn is set, the human is asked — and the answer is
        remembered for every later post by the same artist.
        """
        result = PostResult(post=post, images=[u for u, _ in post.visible])
        sub_ids = {u: s for u, s in post.visible}

        def merge(images):
            for url, sub in images:
                if url not in sub_ids:
                    result.images.append(url)
                    sub_ids[url] = sub

        # Try with no password first. The `Password` class is not reliably
        # present in the markup (some password-gated posts only advertise
        # R15/Follower), so the server's own -2 is what decides whether this
        # post wants a password — not anything parsed off the page.
        num, images = self.expand(post, "")
        attempts: list[str] = []

        if num >= 0:
            result.result_num = num
            merge(images)
        elif num == R_WRONG_PASSWORD:
            for pw in (
                self.book.candidates(post.uid, post.iid)
                + extract_passwords(post.description, extra_passwords)
            ):
                if pw and pw not in attempts:
                    attempts.append(pw)
            # Cap the tries so a chatty description can't become a guessing spree.
            attempts = attempts[:12]

            for password in attempts:
                num, images = self.expand(post, password)
                if num >= 0:
                    result.password = password
                    result.result_num = num
                    merge(images)
                    self.book.remember(post.uid, post.iid, password)
                    break
                if num != R_WRONG_PASSWORD:
                    break  # login/follower/retweet gate — passwords won't help

        # Every guess failed: this is a puzzle/keyword password. Ask.
        if num == R_WRONG_PASSWORD and self.ask_fn:
            while True:
                answer = self.ask_fn(post, attempts)
                if not answer:
                    break
                num, images = self.expand(post, answer)
                if num >= 0:
                    result.password = answer
                    result.result_num = num
                    merge(images)
                    self.book.remember(post.uid, post.iid, answer)
                    break
                if num != R_WRONG_PASSWORD:
                    break
                self.log(f"  '{answer}' rejected.")

        if num < 0:
            result.result_num = num
            result.blocked = RESULT_MEANING.get(num, f"blocked (code {num})")
            if num == R_WRONG_PASSWORD:
                result.blocked = (
                    f"password not found — tried {len(attempts)}: "
                    f"{', '.join(attempts)}" if attempts else
                    "password required, none found in the description"
                )

        if self.prefer_original and result.images:
            result.images = self._upgrade(result, post)
        return result

    # -- images ------------------------------------------------------------

    def _upgrade(self, result: PostResult, post: Post) -> list[str]:
        """
        Swap the `_640.jpg` display URLs for original-resolution ones.

        The originals cannot be reached by editing the display URL: cdn.poipiku
        is CloudFront and answers a bare original with
        `403 MissingKey`, logged in or not. They have to be *asked for* — the
        full-screen view hands back the whole set already signed, with an
        `Expires`/`Signature`/`Key-Pair-Id` query string good for a few minutes,
        which is why this runs per post and the download follows immediately.

        `AD=-1` means "the post itself" and returns every image, in page order;
        passing a sub id would return only the appended ones.
        """
        signed = self.detail_images(post, result.password)
        if len(signed) == len(result.images):
            if self._originals_ok is not True:
                self._originals_ok = True
                self.log("Original-resolution images available.")
            result.signed = True
            result.signed_at = time.time()
            return signed
        # Mismatched counts mean the two views disagree about this post; pairing
        # them by position would rename images. Keep the 640 px set instead.
        if signed:
            self.log(
                f"  detail view returned {len(signed)} images for "
                f"{len(result.images)} — keeping 640px."
            )
        elif self._originals_ok is not False:
            self._originals_ok = False
            self.log("Original-resolution images unavailable — using 640px.")
        return result.images

    def detail_images(self, post: Post, password: str | None = None) -> list[str]:
        """
        Signed original URLs for a post, newest-first as the page orders them.

        An R-18 post answers this call with the signed *notice graphic* and
        nothing else, so the list can come back empty once placeholders are
        filtered out — that means "no originals for this post", not an error.
        """
        try:
            r = self._post(
                "/f/ShowIllustDetailF.jsp",
                {"ID": post.uid, "TD": post.iid, "AD": -1, "PAS": password or ""},
                post.url,
            )
            data = r.json()
        except (requests.RequestException, ValueError):
            return []
        if data.get("result") != 1:
            return []
        return [
            html.unescape(u)
            for u in re.findall(r'<img[^>]+src="([^"]+)"', data.get("html") or "")
            if not is_placeholder(u)
        ]

    def download_post(
        self,
        result: PostResult,
        out_dir: Path,
        log_fn=None,
        error_fn=None,
        cancel_fn=None,
        file_progress_fn=None,
        preview_fn=None,
        skip_existing: bool = True,
    ) -> dict:
        """Save every image of an unlocked post. Returns {'files', 'bytes', 'skipped'}."""
        log = log_fn or self.log
        err = error_fn or log
        stats = {"files": 0, "bytes": 0, "skipped": 0}

        post = result.post
        artist = sanitize_filename(post.artist) or post.uid
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)

        # Worked on a copy: re-signing swaps every remaining URL, and mutating
        # the list being iterated would skip images.
        urls = list(result.images)

        def resign() -> bool:
            """Ask for a fresh signed set. False if it cannot be lined up."""
            fresh = self.detail_images(post, result.password)
            if len(fresh) != len(urls):
                return False
            urls[:] = fresh
            result.signed_at = time.time()
            return True

        for index in range(1, len(urls) + 1):
            if cancel_fn and cancel_fn():
                break

            # A CloudFront signature is good for 60 s, which a long post
            # outlives — renew before it lapses rather than after the 403s.
            if (
                result.signed
                and time.time() - result.signed_at > SIGNATURE_TTL - SIGNATURE_MARGIN
                and not resign()
            ):
                err("  Could not renew the download signature — "
                    "remaining images may fail.")
                result.signed = False

            url = urls[index - 1]
            stem = f"{artist}_{post.iid}_{index:02d}"
            ext = _extension_from_url(url)
            name = f"{stem}{ext}"
            target = out_dir / name

            # Match on the stem, not the guessed extension: the file may have
            # been saved as .webp last run, and re-downloading it every time
            # would defeat the point of skipping.
            if skip_existing and any(
                p.suffix != ".part" and p.stat().st_size > 0
                for p in out_dir.glob(stem + ".*")
            ):
                stats["skipped"] += 1
                continue

            try:
                if self.image_delay:
                    time.sleep(self.image_delay)
                resp = self.session.get(
                    url, stream=True, timeout=60, headers={"Referer": post.url},
                )
                # 403 on a signed URL means the signature lapsed, never that a
                # login is needed — CloudFront says the same thing either way.
                # One renewal is worth a retry before giving the image up.
                if resp.status_code == 403 and result.signed:
                    resp.close()
                    if resign():
                        url = urls[index - 1]
                        resp = self.session.get(
                            url, stream=True, timeout=60,
                            headers={"Referer": post.url},
                        )
                with resp:
                    if resp.status_code != 200:
                        err(f"  HTTP {resp.status_code} for {name}")
                        continue
                    ctype = resp.headers.get("Content-Type", "")
                    if ctype.startswith("image/"):
                        real = "." + ctype.split("/")[-1].split(";")[0]
                        real = {".jpeg": ".jpg"}.get(real, real)
                        if real != ext:
                            target = out_dir / f"{stem}{real}"
                    total = int(resp.headers.get("Content-Length", 0))
                    written = 0
                    head = b""
                    tmp = out_dir / f"{stem}.part"
                    with open(tmp, "wb") as fh:
                        for chunk in resp.iter_content(65536):
                            if cancel_fn and cancel_fn():
                                break
                            if not head:
                                head = chunk[:12]
                            fh.write(chunk)
                            written += len(chunk)
                            if file_progress_fn:
                                file_progress_fn(target.name, written, total)
                    if cancel_fn and cancel_fn():
                        tmp.unlink(missing_ok=True)
                        break
                    # The bytes are the last word on what this file actually is.
                    sniffed = _extension_from_bytes(head)
                    if sniffed and sniffed != target.suffix:
                        target = out_dir / f"{stem}{sniffed}"
                    tmp.replace(target)

                stats["files"] += 1
                stats["bytes"] += written
                log(f"  saved {target.name} ({written / 1024:.0f} KB)")
                if preview_fn:
                    preview_fn(str(target))
            except requests.RequestException as exc:
                err(f"  Failed {name}: {exc}")

        return stats


# ===========================================================================
# Parsing helpers
# ===========================================================================

def _html_to_text(fragment: str) -> str:
    text = re.sub(r"<br\s*/?>", "\n", fragment, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    return html.unescape(text).strip()


def _parse_images(markup: str) -> list[tuple[str, str]]:
    """
    Pull (image_url, sub_id) pairs out of Poipiku markup.

    Each image sits inside an <a onclick="showIllustDetail(uid, iid, sub)">
    wrapper, so the sub id is read from the anchor preceding the <img>.

    Gate notice graphics are dropped here, at the single point every caller
    goes through, so no part of the program has to think about them again.
    """
    pairs: list[tuple[str, str]] = []
    seen: set[str] = set()
    pattern = re.compile(
        r'showIllustDetail\(\s*\d+\s*,\s*\d+\s*,\s*(-?\d+)\s*\)[^>]*>\s*'
        r'<img[^>]+src="([^"]+)"',
        re.S,
    )
    for m in pattern.finditer(markup):
        sub, url = m.group(1), html.unescape(m.group(2))
        if url not in seen and not is_placeholder(url):
            seen.add(url)
            pairs.append((url, sub))

    if not pairs:  # markup without the detail wrapper
        for m in re.finditer(r'class="IllustItemThumbImg"[^>]+src="([^"]+)"', markup):
            url = html.unescape(m.group(1))
            if url not in seen and not is_placeholder(url):
                seen.add(url)
                pairs.append((url, "-1"))
    return pairs


def _extension_from_url(url: str) -> str:
    # Signed originals carry ?Expires=…&Signature=…&Key-Pair-Id=…, so match the
    # path only — otherwise every original would fall through to the default.
    url = url.split("?", 1)[0].split("#", 1)[0]
    m = re.search(r"\.(jpeg|jpg|png|gif|webp)(?:_\d+\.jpg)?$", url, re.I)
    if not m:
        return ".jpg"
    ext = m.group(1).lower()
    return ".jpg" if ext == "jpeg" else f".{ext}"


def _extension_from_bytes(head: bytes) -> str | None:
    """
    Identify an image from its first bytes, or None if it is not one we know.

    Needed because neither the URL nor the response can be trusted: some
    originals are WebP served as `application/octet-stream`, which used to be
    saved as `.jpg` and then refused by viewers.
    """
    if head.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ".webp"
    return None


def sanitize_filename(text: str) -> str:
    cleaned = re.sub(r"[^\w\-. ]", "", text or "", flags=re.UNICODE).strip()
    return re.sub(r"\s+", "_", cleaned)[:60]


# ===========================================================================
# High-level runners (shared by CLI and GUI)
# ===========================================================================

_POST_PATH_RE = re.compile(r"^/(\d+)/(\d+)\.html?$")


def parse_post_ref(target: str) -> tuple[str, str] | None:
    """
    Return (user_id, post_id) if `target` names one submission, else None.

    Accepts the post page URL (`https://poipiku.com/<uid>/<iid>.html`), the
    detail-view URL the site's own links use
    (`…/IllustDetailPcV.jsp?ID=<uid>&TD=<iid>`), and the bare `<uid>/<iid>`
    shorthand. Anything else — a bare id, a profile URL, an @handle — is an
    artist reference, so this returns None and the caller falls back to
    `download_user`.
    """
    target = target.strip()

    if target.startswith("http"):
        parsed = urlparse(target)
        m = _POST_PATH_RE.match(parsed.path)
        if m:
            return m.group(1), m.group(2)
        query = parse_qs(parsed.query)
        uid = (query.get("ID") or [""])[0]
        iid = (query.get("TD") or [""])[0]
        if uid.isdigit() and iid.isdigit():
            return uid, iid
        return None

    m = re.fullmatch(r"(\d+)\s*/\s*(\d+)(?:\.html?)?", target)
    return (m.group(1), m.group(2)) if m else None


def _process_post(
    client: Poipiku,
    post: Post,
    dest: Path,
    totals: dict,
    extra_passwords, log, err, cancel_fn,
    file_progress_fn, preview_fn, skip_existing,
) -> None:
    """Unlock one post and save whatever it yields, folding stats into `totals`."""
    result = client.unlock(post, extra_passwords)
    if result.password:
        log(f"  unlocked with password '{result.password}'")
    if result.blocked:
        err(f"  skipped — {result.blocked}")
        totals["blocked"].append({
            "iid": post.iid,
            "url": post.url,
            "reason": result.blocked,
            "description": post.description,
            "gates": post.gates,
        })

    # A gated post's only "image" is the notice graphic, which never reaches
    # here — so an empty list is the normal outcome for a locked post, and
    # also for a text/novel post, whose appended parts are prose.
    if not result.images:
        if not result.blocked:
            log("  no images on this post")
        return

    stats = client.download_post(
        result, dest,
        log_fn=log, error_fn=err, cancel_fn=cancel_fn,
        file_progress_fn=file_progress_fn, preview_fn=preview_fn,
        skip_existing=skip_existing,
    )
    totals["posts"] += 1
    totals["files"] += stats["files"]
    totals["bytes"] += stats["bytes"]
    totals["skipped"] += stats["skipped"]


def download_single(
    client: Poipiku,
    uid: str,
    iid: str,
    out_dir: Path,
    extra_passwords: list[str] | None = None,
    per_artist_folder: bool = True,
    log_fn=None,
    error_fn=None,
    cancel_fn=None,
    progress_fn=None,
    file_progress_fn=None,
    preview_fn=None,
    skip_existing: bool = True,
    write_report: bool = True,
) -> dict:
    """
    Download one submission.

    Same return shape as `download_user`, so callers can add the two together.
    Password handling is identical — the book is consulted and updated, and a
    still-locked post is reported the same way.
    """
    log = log_fn or client.log
    err = error_fn or log
    totals = {"posts": 0, "files": 0, "bytes": 0, "skipped": 0, "blocked": []}

    log(f"Post {iid} by artist {uid} — fetching…")
    post = client.fetch_post(uid, iid)

    dest = Path(out_dir)
    if per_artist_folder:
        dest = dest / (sanitize_filename(post.artist) or uid)

    gates = f" [{', '.join(post.gates)}]" if post.gates else ""
    log(f"[1/1] {iid}{gates}")

    _process_post(
        client, post, dest, totals,
        extra_passwords, log, err, cancel_fn,
        file_progress_fn, preview_fn, skip_existing,
    )
    if progress_fn:
        progress_fn(1, 1)

    if totals["blocked"] and write_report:
        report = write_locked_report(dest, uid, totals["blocked"])
        log(f"Locked post listed in {report}")
    return totals


def download_user(
    client: Poipiku,
    target: str,
    out_dir: Path,
    max_pages: int = 0,
    tag: str = "",
    limit: int = 0,
    extra_passwords: list[str] | None = None,
    per_artist_folder: bool = True,
    log_fn=None,
    error_fn=None,
    cancel_fn=None,
    progress_fn=None,
    file_progress_fn=None,
    preview_fn=None,
    skip_existing: bool = True,
) -> dict:
    """
    Download every reachable image from one artist.

    Returns {'posts', 'files', 'bytes', 'skipped', 'blocked': [(iid, reason)]}.
    """
    log = log_fn or client.log
    err = error_fn or log
    totals = {"posts": 0, "files": 0, "bytes": 0, "skipped": 0, "blocked": []}

    uid = client.resolve_target(target)
    log(f"Artist id {uid} — listing posts…")
    post_ids = client.list_posts(uid, max_pages=max_pages, tag=tag, cancel_fn=cancel_fn)
    if limit:
        post_ids = post_ids[:limit]
    log(f"{len(post_ids)} posts to process.")

    dest = Path(out_dir)
    for index, iid in enumerate(post_ids, start=1):
        if cancel_fn and cancel_fn():
            log("Cancelled.")
            break
        try:
            post = client.fetch_post(uid, iid)
        except requests.RequestException as exc:
            err(f"[{index}/{len(post_ids)}] {iid}: {exc}")
            continue

        # Pick the artist subfolder from the first post that actually loads —
        # keying it to index == 1 would scatter files if that one errored out.
        if per_artist_folder and dest == Path(out_dir):
            dest = Path(out_dir) / (sanitize_filename(post.artist) or uid)

        gates = f" [{', '.join(post.gates)}]" if post.gates else ""
        log(f"[{index}/{len(post_ids)}] {iid}{gates}")

        _process_post(
            client, post, dest, totals,
            extra_passwords, log, err, cancel_fn,
            file_progress_fn, preview_fn, skip_existing,
        )
        if progress_fn:
            progress_fn(index, len(post_ids))

    if totals["blocked"]:
        report = write_locked_report(dest, uid, totals["blocked"])
        log(f"{len(totals['blocked'])} locked post(s) listed in {report}")

    return totals


# ===========================================================================
# Maintenance — clearing notice graphics saved by older runs
# ===========================================================================

_NUMBERED_RE = re.compile(r"^(?P<stem>.+)_(?P<index>\d+)(?P<ext>\.[A-Za-z0-9]+)$")


def find_placeholder_files(root: Path, cancel_fn=None) -> list[Path]:
    """Every saved gate-notice graphic under `root`, identified by content."""
    found: list[Path] = []
    for path in sorted(Path(root).rglob("*")):
        if cancel_fn and cancel_fn():
            break
        if not path.is_file() or path.suffix.lower() not in IMAGE_SUFFIXES:
            continue
        try:
            if path.stat().st_size > _PLACEHOLDER_MAX_BYTES:
                continue
            digest = hashlib.md5(path.read_bytes()).hexdigest()
        except OSError:
            continue
        if digest in PLACEHOLDER_HASHES:
            found.append(path)
    return found


def trash_file(path: Path) -> None:
    """
    Move a file to the desktop Trash. Never deletes outright.

    Raises RuntimeError if no trash helper is available, so a caller can stop
    rather than fall back to an unrecoverable delete.
    """
    for argv in (["gio", "trash", "--"], ["trash-put", "--"], ["kioclient5", "move", str(path), "trash:/"]):
        if shutil.which(argv[0]) is None:
            continue
        cmd = argv if argv[0] == "kioclient5" else argv + [str(path)]
        if subprocess.run(cmd, capture_output=True).returncode == 0:
            return
    raise RuntimeError(
        f"No working trash helper (gio/trash-put/kioclient5) for {path}. "
        f"Nothing was deleted."
    )


def clean_placeholder_files(
    root: Path, log_fn=print, dry_run: bool = True, cancel_fn=None
) -> dict:
    """
    Trash saved notice graphics and close the gap they leave in the numbering.

    Older runs saved a gated post's notice graphic as image 1, pushing the real
    art to _02 onward. Now that the graphic is filtered out, a fresh run numbers
    that same art from _01 — so removing the graphic alone would leave every
    file one ahead of where a re-run expects it, and the post would be fetched
    all over again. Renumbering the survivors down reproduces exactly what a
    re-run would write, without downloading anything.
    """
    log = log_fn
    stats = {"trashed": 0, "renamed": 0, "posts": 0}
    victims = find_placeholder_files(root, cancel_fn=cancel_fn)
    if cancel_fn and cancel_fn():
        log("Cancelled.")
        return stats
    if not victims:
        log("No notice graphics found — nothing to clean.")
        return stats

    for path in victims:
        if cancel_fn and cancel_fn():
            log("Cancelled.")
            break
        m = _NUMBERED_RE.match(path.name)
        if not m:
            log(f"  ? {path} — unexpected name, left alone")
            continue
        stem, index = m.group("stem"), int(m.group("index"))
        kind = PLACEHOLDER_HASHES[hashlib.md5(path.read_bytes()).hexdigest()]
        stats["posts"] += 1
        log(f"{path.relative_to(root)}  ({kind})")

        # Survivors that sit after the graphic, in ascending order so each
        # rename lands on a slot the previous one just vacated.
        shifts: list[tuple[Path, Path]] = []
        for sibling in path.parent.iterdir():
            sm = _NUMBERED_RE.match(sibling.name)
            if not sm or sm.group("stem") != stem or sibling == path:
                continue
            n = int(sm.group("index"))
            if n > index:
                shifts.append((sibling, sibling.with_name(f"{stem}_{n - 1:02d}{sm.group('ext')}")))
        shifts.sort(key=lambda pair: pair[0].name)

        if dry_run:
            log(f"    would trash, and renumber {len(shifts)} file(s)")
            stats["trashed"] += 1
            stats["renamed"] += len(shifts)
            continue

        trash_file(path)
        stats["trashed"] += 1
        log("    trashed")
        moved = 0
        for src, dst in shifts:
            if dst.exists():
                log(f"    ! {dst.name} already exists — {src.name} left alone")
                continue
            src.rename(dst)
            moved += 1
        stats["renamed"] += moved
        if moved:
            log(f"    renumbered {moved} file(s)")

    return stats


def write_locked_report(out_dir: Path, uid: str, blocked: list[dict]) -> Path:
    """
    Write the still-locked posts to a JSON file next to the downloads.

    This is the worklist for puzzle passwords: it carries each post's URL and
    full description, so the answers can be filled into `password` and the run
    repeated with --locked-file to unlock them in one pass.
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"locked_{uid}.json"
    payload = [{**entry, "password": ""} for entry in blocked]
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return path


def apply_locked_file(path: str | Path, book: PasswordBook) -> int:
    """Load a filled-in locked_*.json into the password book. Returns the count."""
    entries = json.loads(Path(path).read_text(encoding="utf-8"))
    added = 0
    for entry in entries:
        password = (entry.get("password") or "").strip()
        url = entry.get("url", "")
        m = re.search(r"/(\d+)/(\d+)\.html", url)
        if password and m:
            book.remember(m.group(1), m.group(2), password)
            added += 1
    return added


# ===========================================================================
# CLI
# ===========================================================================

def _cli_ask(post: Post, tried: list[str]) -> str | None:
    """Interactive password prompt for --ask; blank or EOF gives up on the post."""
    print(f"\n  🔒 {post.url} needs a password.")
    if post.description:
        for line in post.description.splitlines():
            print(f"     | {line}")
    if tried:
        print(f"     already tried: {', '.join(tried)}")
    try:
        answer = input("     password (blank to skip): ").strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return None
    return answer or None


def _main() -> int:
    parser = argparse.ArgumentParser(
        description="Download images from a Poipiku artist, unlocking "
                    "password-protected posts automatically.",
        epilog="Passwords are read from each post's own description text. "
               "Follower-only and login-only posts need a session: run "
               "`gui.py` to log in, or pass --cookies path/to/cookies.txt.",
    )
    parser.add_argument("target", nargs="?",
                        help="user id, profile URL, @handle, or a single post "
                             "(https://poipiku.com/<user-id>/<post-id>.html)")
    parser.add_argument("--all-posts", action="store_true",
                        help="given a post URL, download that artist's whole "
                             "gallery instead of just the one submission")
    parser.add_argument("-o", "--output", default=str(DEFAULT_DOWNLOAD_DIR),
                        help=f"output folder (default: {DEFAULT_DOWNLOAD_DIR})")
    parser.add_argument("-p", "--pages", type=int, default=0,
                        help="max listing pages, 0 = all (default: 0)")
    parser.add_argument("-t", "--tag", default="",
                        help="only posts carrying this tag")
    parser.add_argument("-n", "--limit", type=int, default=0,
                        help="stop after this many posts, 0 = no limit")
    parser.add_argument("--password", action="append", default=[], metavar="PW",
                        help="extra password to try (repeatable)")
    parser.add_argument("--ask", action="store_true",
                        help="prompt for a password when a post cannot be "
                             "unlocked automatically (puzzle/keyword passwords); "
                             "answers are remembered for later posts")
    parser.add_argument("--remember", action="append", default=[], metavar="PW",
                        help="add a password to the permanent global book (repeatable)")
    parser.add_argument("--locked-file", metavar="FILE",
                        help="load a filled-in locked_<uid>.json into the password book")
    parser.add_argument("--forget", action="store_true",
                        help="erase all remembered passwords, then exit")
    parser.add_argument("--clean-placeholders", action="store_true",
                        help="find gate notice graphics (R-18/warning/follower) "
                             "saved into the output folder by older runs, move "
                             "them to the Trash and close the numbering gap; "
                             "lists what it would do unless --apply is given")
    parser.add_argument("--apply", action="store_true",
                        help="with --clean-placeholders, actually make the changes")
    parser.add_argument("--cookies", metavar="FILE",
                        help="import a Netscape cookies.txt and store it")
    parser.add_argument("--check-login", action="store_true",
                        help="report whether the stored session is valid, then exit")
    parser.add_argument("--logout", action="store_true",
                        help="delete the stored session, then exit")
    parser.add_argument("--delay-min", type=float, default=DEFAULT_DELAY_MIN,
                        help=f"min seconds between page requests (default: {DEFAULT_DELAY_MIN})")
    parser.add_argument("--delay-max", type=float, default=DEFAULT_DELAY_MAX,
                        help=f"max seconds between page requests (default: {DEFAULT_DELAY_MAX})")
    parser.add_argument("--no-original", action="store_true",
                        help="keep the 640px display images, skip original resolution")
    parser.add_argument("--flat", action="store_true",
                        help="write into the output folder directly, no per-artist subfolder")
    parser.add_argument("--redownload", action="store_true",
                        help="re-fetch files that already exist on disk")
    parser.add_argument("--version", action="version", version=f"poipiku {VERSION}")
    args = parser.parse_args()

    if args.logout:
        clear_cookies()
        print("Stored session cleared.")
        return 0

    if args.clean_placeholders:
        root = Path(args.output).expanduser()
        if not root.is_dir():
            print(f"No such folder: {root}", file=sys.stderr)
            return 1
        print(f"Scanning {root} …")
        try:
            stats = clean_placeholder_files(root, dry_run=not args.apply)
        except RuntimeError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        verb = "Would trash" if not args.apply else "Trashed"
        print(f"\n{verb} {stats['trashed']} notice graphic(s) across "
              f"{stats['posts']} post(s); "
              f"{'would renumber' if not args.apply else 'renumbered'} "
              f"{stats['renamed']} file(s).")
        if stats["trashed"] and not args.apply:
            print("Re-run with --apply to make the changes "
                  "(files go to the Trash, not deleted).")
        return 0

    book = PasswordBook()

    if args.forget:
        PASSWORD_BOOK_FILE.unlink(missing_ok=True)
        print("Remembered passwords erased.")
        return 0

    for pw in args.remember:
        book.add_global(pw)
    if args.remember:
        print(f"Added {len(args.remember)} password(s) to the global book.")

    if args.locked_file:
        added = apply_locked_file(args.locked_file, book)
        print(f"Loaded {added} password(s) from {args.locked_file}.")
        if not args.target:
            return 0

    if args.cookies:
        cookies = cookies_from_txt(args.cookies)
        if not cookies:
            print("No poipiku.com cookies found in that file.", file=sys.stderr)
            return 1
        save_cookies(cookies)
        print(f"Stored {len(cookies)} cookies from {args.cookies}.")

    client = Poipiku(
        delay_min=args.delay_min,
        delay_max=args.delay_max,
        prefer_original=not args.no_original,
        book=book,
        ask_fn=_cli_ask if args.ask else None,
    )

    logged_in, who = client.login_state()
    if logged_in:
        print(f"Session: logged in{f' (uid {who})' if who else ''}")
    else:
        print("Session: anonymous — follower-only posts and original-size "
              "images will be unavailable.")

    if args.check_login:
        return 0 if logged_in else 1

    if not args.target:
        parser.error("a target is required (user id, URL, or @handle)")

    started = time.time()
    single = None if args.all_posts else parse_post_ref(args.target)
    try:
        if single:
            uid, iid = single
            totals = download_single(
                client, uid, iid, Path(args.output).expanduser(),
                extra_passwords=args.password,
                per_artist_folder=not args.flat,
                skip_existing=not args.redownload,
            )
        else:
            totals = download_user(
                client, args.target, Path(args.output).expanduser(),
                max_pages=args.pages,
                tag=args.tag,
                limit=args.limit,
                extra_passwords=args.password,
                per_artist_folder=not args.flat,
                skip_existing=not args.redownload,
            )
    except KeyboardInterrupt:
        print("\nInterrupted.")
        return 130
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(
        f"\n── Summary ──  posts: {totals['posts']}  │  "
        f"files: {totals['files']}  │  skipped: {totals['skipped']}  │  "
        f"{totals['bytes'] / 1048576:.1f} MB  │  "
        f"{time.time() - started:.0f}s"
    )
    if totals["blocked"]:
        print(f"\n{len(totals['blocked'])} post(s) could not be unlocked:")
        for entry in totals["blocked"]:
            print(f"  {entry['url']} — {entry['reason']}")
        print("\nFill the \"password\" fields in the locked_<uid>.json written "
              "to the output folder, then re-run with --locked-file <that file>.")
    return 0


if __name__ == "__main__":
    sys.exit(_main())
