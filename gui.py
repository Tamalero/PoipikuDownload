#!/usr/bin/env python3
"""
Poipiku downloader — PyQt6 frontend.

All the logic lives in poipiku.py; this file is only UI wiring:
  * a built-in login window (QtWebEngine) that runs Poipiku's normal
    "login with Twitter" flow and keeps the resulting session cookies
  * a cookies.txt import as a fallback when QtWebEngine is unavailable
  * a queue of artists, progress, preview and log
  * a prompt for puzzle passwords that cannot be read off the description
"""

from __future__ import annotations

import importlib.util
import os
import sys
import threading
from pathlib import Path

from PyQt6.QtCore import Qt, QThread, QUrl, pyqtSignal
from PyQt6.QtGui import (
    QAction, QColor, QDesktopServices, QPixmap, QTextCharFormat, QTextCursor,
)
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QDoubleSpinBox, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QInputDialog,
    QLabel, QLineEdit, QMainWindow, QMessageBox, QPlainTextEdit, QProgressBar,
    QPushButton, QSpinBox, QSplitter, QTextEdit, QVBoxLayout, QWidget,
)

import poipiku as pk

WEBENGINE_HINT = (
    "The built-in login window needs QtWebEngine, which is not installed.\n\n"
    "Install it with:\n    sudo pacman -S python-pyqt6-webengine\n\n"
    "Until then, use File → Import cookies.txt… instead: log in to Poipiku "
    "in your browser, export cookies with a 'Get cookies.txt LOCALLY' "
    "extension, and load the file here."
)


def webengine_installed() -> bool:
    """
    Is the QtWebEngine binding present?

    Answered from the module finder, without importing it: importing
    QtWebEngineWidgets has side effects and, once a QApplication exists, fails
    outright (see main()). Only this tells "not installed" apart from "imported
    too late", which are otherwise both ImportError.
    """
    return importlib.util.find_spec("PyQt6.QtWebEngineWidgets") is not None


# ===========================================================================
# Login window
# ===========================================================================

class LoginDialog(QDialog):
    """
    Embedded browser for Poipiku's own login flow.

    Poipiku authenticates through Twitter/X OAuth, so there is no password to
    store — the dialog just watches the profile's cookie jar and keeps every
    poipiku.com cookie the flow produces.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        from PyQt6.QtNetwork import QNetworkCookie
        from PyQt6.QtWebEngineCore import QWebEngineProfile
        from PyQt6.QtWebEngineWidgets import QWebEngineView

        self.setWindowTitle("Log in to Poipiku")
        self.resize(1000, 800)
        self.cookies: dict[str, str] = dict(pk.load_cookies())

        storage = pk.CONFIG_DIR / "webengine"
        storage.mkdir(parents=True, exist_ok=True)
        self.profile = QWebEngineProfile("poipiku", self)
        self.profile.setPersistentStoragePath(str(storage))
        self.profile.setCachePath(str(storage / "cache"))
        self.profile.setPersistentCookiesPolicy(
            QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies
        )
        # X/Twitter refuses to render its OAuth pages for user agents that look
        # like an embedded webview, so present the same UA the downloader uses.
        self.profile.setHttpUserAgent(pk.USER_AGENT)
        store = self.profile.cookieStore()
        store.cookieAdded.connect(self._on_cookie)

        # Only cookies the server *sets* while this window is open can be seen —
        # the store cannot be enumerated, and loadAllCookies() does not re-emit
        # what the profile restored from disk. So drop Poipiku's own cookies
        # first: the site then issues a fresh, complete set that we do see.
        # Cookies for x.com are left alone, so a remembered Twitter login still
        # saves the user a step.
        for name in ("JSESSIONID", "POIPIKU_LK"):
            stale = QNetworkCookie(name.encode())
            stale.setDomain("poipiku.com")
            stale.setPath("/")
            store.deleteCookie(stale, QUrl(pk.BASE))

        self.view = QWebEngineView(self)

        # X's login page logs a torrent of CSP violations, FedCM errors and
        # deprecation notices to the JS console, and Qt forwards every one to
        # our terminal as `js: …`. None of it is actionable here.
        class QuietPage(type(self.view.page())):
            def javaScriptConsoleMessage(self, level, message, line, source):
                pass

        self.view.setPage(QuietPage(self.profile, self.view))
        self.view.setUrl(QUrl(pk.LOGIN_START_URL))

        self.status = QLabel(
            "Press “Log in with Twitter”, or use Poipiku's own login button. "
            "Come back here and press Done once you land back on Poipiku."
        )
        buttons = QDialogButtonBox()
        tw = buttons.addButton(
            "Log in with Twitter", QDialogButtonBox.ButtonRole.ActionRole
        )
        tw.clicked.connect(lambda: self.view.setUrl(QUrl(pk.LOGIN_TWITTER_URL)))
        buttons.addButton("Done", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton("Cancel", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(self.status)
        layout.addWidget(self.view, 1)
        layout.addWidget(buttons)

    @staticmethod
    def _text(value) -> str:
        """
        QNetworkCookie mixes its return types: domain() hands back a str while
        name()/value() hand back QByteArray. Coercing the str with bytes() throws,
        and an exception raised inside a slot aborts the whole process — which is
        what used to happen the moment the login page set its first cookie.
        """
        if isinstance(value, str):
            return value
        return bytes(value).decode(errors="replace")

    def _on_cookie(self, cookie):
        domain = self._text(cookie.domain())
        if "poipiku.com" not in domain:
            return
        name = self._text(cookie.name())
        value = self._text(cookie.value())
        if not value:
            # Poipiku hands out an empty POIPIKU_LK to anonymous visitors.
            # Storing it would overwrite a working login key with nothing.
            return
        self.cookies[name] = value
        self.status.setText(f"Captured {len(self.cookies)} Poipiku cookies…")

    def accept(self):
        if self.cookies:
            pk.save_cookies(self.cookies)
        super().accept()


class PasswordPromptDialog(QDialog):
    """Ask the human for a password that could not be read off the description."""

    def __init__(self, url: str, description: str, tried: list[str], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Password needed")
        self.resize(560, 380)

        desc = QTextEdit(self)
        desc.setReadOnly(True)
        desc.setPlainText(description or "(no description)")

        self.field = QLineEdit(self)
        self.field.setPlaceholderText("password (leave blank to skip this post)")

        self.remember = QCheckBox("Also try this password on every later artist", self)

        link = QLabel(f'<a href="{url}">{url}</a>', self)
        link.setOpenExternalLinks(True)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("This post is locked. Its description reads:", self))
        layout.addWidget(desc, 1)
        if tried:
            layout.addWidget(QLabel(f"Already tried: {', '.join(tried)}", self))
        layout.addWidget(link)
        layout.addWidget(self.field)
        layout.addWidget(self.remember)
        layout.addWidget(buttons)
        self.field.setFocus()


# ===========================================================================
# Worker
# ===========================================================================

class DownloadWorker(QThread):
    log = pyqtSignal(str)
    error = pyqtSignal(str)
    progress = pyqtSignal(int, int)
    file_progress = pyqtSignal(str, int, int)
    preview = pyqtSignal(str)
    password_needed = pyqtSignal(str, str, list)
    done = pyqtSignal(bool, str)

    def __init__(self, targets: list[str], options: dict, parent=None):
        super().__init__(parent)
        self.targets = targets
        self.options = options
        self._stop = False
        # Handshake for password_needed: the worker blocks here while the GUI
        # thread shows the dialog.
        self._answer_ready = threading.Event()
        self._answer: str | None = None

    def cancel(self):
        self._stop = True
        self._answer = None
        self._answer_ready.set()

    def provide_password(self, password: str | None):
        self._answer = password or None
        self._answer_ready.set()

    def _ask(self, post: pk.Post, tried: list[str]) -> str | None:
        if self._stop:
            return None
        self._answer_ready.clear()
        self.password_needed.emit(post.url, post.description, list(tried))
        self._answer_ready.wait()
        return self._answer

    def run(self):
        opt = self.options
        client = pk.Poipiku(
            delay_min=opt["delay_min"],
            delay_max=opt["delay_max"],
            image_delay=opt["image_delay"],
            log_fn=self.log.emit,
            prefer_original=opt["original"],
            ask_fn=self._ask if opt["ask"] else None,
        )

        grand = {"posts": 0, "files": 0, "bytes": 0, "skipped": 0, "blocked": 0}
        try:
            for number, target in enumerate(self.targets, start=1):
                if self._stop:
                    break
                self.log.emit(f"\n=== [{number}/{len(self.targets)}] {target} ===")
                # A line naming one submission downloads just that submission;
                # anything else (id, profile URL, @handle) is a whole artist.
                # "All posts" overrides that and takes the artist either way.
                single = None if opt.get("all_posts") else pk.parse_post_ref(target)
                common = dict(
                    extra_passwords=opt["passwords"],
                    per_artist_folder=opt["per_artist"],
                    skip_existing=opt["skip_existing"],
                    log_fn=self.log.emit,
                    error_fn=self.error.emit,
                    cancel_fn=lambda: self._stop,
                    progress_fn=self.progress.emit,
                    file_progress_fn=self.file_progress.emit,
                    preview_fn=self.preview.emit,
                )
                try:
                    if single:
                        totals = pk.download_single(
                            client, single[0], single[1], Path(opt["output"]),
                            **common,
                        )
                    else:
                        totals = pk.download_user(
                            client, target, Path(opt["output"]),
                            max_pages=opt["pages"],
                            tag=opt["tag"],
                            limit=opt["limit"],
                            **common,
                        )
                except ValueError as exc:
                    self.error.emit(f"{target}: {exc}")
                    continue
                except Exception as exc:  # network, parse, disk — keep the queue alive
                    self.error.emit(f"{target}: {type(exc).__name__}: {exc}")
                    continue

                for key in ("posts", "files", "bytes", "skipped"):
                    grand[key] += totals[key]
                grand["blocked"] += len(totals["blocked"])
        except Exception as exc:
            self.done.emit(False, f"{type(exc).__name__}: {exc}")
            return

        self.log.emit(
            f"\n── Summary ──  Posts: {grand['posts']}  │  "
            f"Files: {grand['files']}  │  Skipped: {grand['skipped']}  │  "
            f"Locked: {grand['blocked']}  │  {grand['bytes'] / 1048576:.1f} MB"
        )
        if self._stop:
            self.done.emit(False, "Cancelled.")
        else:
            self.done.emit(
                True,
                f"Done — {grand['files']} files · {grand['bytes'] / 1048576:.1f} MB"
                + (f" · {grand['blocked']} still locked" if grand["blocked"] else ""),
            )


class LoginChecker(QThread):
    """Background session check so the UI never blocks on the network."""
    checked = pyqtSignal(bool, str)

    def run(self):
        try:
            client = pk.Poipiku(delay_min=0, delay_max=0)
            self.checked.emit(*client.login_state())
        except Exception:
            self.checked.emit(False, "")


class CleanupWorker(QThread):
    """
    Runs the notice-graphic cleanup off the UI thread.

    It hashes every small image under the output folder, which on a large
    library is thousands of reads — far too slow to do in a click handler.
    """
    log = pyqtSignal(str)
    error = pyqtSignal(str)
    done = pyqtSignal(bool, dict)

    def __init__(self, root: Path, dry_run: bool, parent=None):
        super().__init__(parent)
        self.root = Path(root)
        self.dry_run = dry_run
        self._stop = False

    def cancel(self):
        self._stop = True

    def run(self):
        try:
            stats = pk.clean_placeholder_files(
                self.root, log_fn=self.log.emit, dry_run=self.dry_run,
                cancel_fn=lambda: self._stop,
            )
        except Exception as exc:
            # A missing trash helper raises rather than delete outright, so
            # this path means "nothing was removed" — say so plainly.
            self.error.emit(f"{type(exc).__name__}: {exc}")
            self.done.emit(False, {})
            return
        self.done.emit(True, stats)


class CleanupDialog(QDialog):
    """
    Find and clear gate notice graphics saved by older runs.

    Deliberately two-step: it always scans and shows exactly what it found
    before anything is touched, and the destructive button stays disabled
    until a scan has actually turned something up.
    """

    def __init__(self, root: Path, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Clean up gate notice graphics")
        self.resize(760, 520)
        self.root = Path(root)
        self.worker: CleanupWorker | None = None
        self._found = 0

        layout = QVBoxLayout(self)
        blurb = QLabel(
            "A gated post shows a notice graphic (R-18 roundel, warning "
            "triangle, follower star) in place of its cover. Older versions "
            "saved those as image 01 of the post.\n\n"
            "This finds them by content, moves them to the <b>Trash</b> (never "
            "deletes), and renumbers each post's remaining files down one — so "
            "the numbering matches what a fresh run writes, and those posts are "
            "not downloaded all over again.",
            self,
        )
        blurb.setWordWrap(True)
        blurb.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(blurb)
        layout.addWidget(QLabel(f"Folder: {self.root}", self))

        self.txt_log = QTextEdit(self)
        self.txt_log.setReadOnly(True)
        self.txt_log.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap)
        self.txt_log.setStyleSheet("font-family: monospace; font-size: 11px;")
        layout.addWidget(self.txt_log, 1)

        row = QHBoxLayout()
        self.btn_scan = QPushButton("Scan again", self)
        self.btn_scan.clicked.connect(lambda: self._run(dry_run=True))
        self.btn_apply = QPushButton("Move to Trash && renumber", self)
        self.btn_apply.setEnabled(False)
        self.btn_apply.clicked.connect(self._confirm_apply)
        self.btn_close = QPushButton("Close", self)
        self.btn_close.clicked.connect(self.reject)
        row.addWidget(self.btn_scan)
        row.addStretch(1)
        row.addWidget(self.btn_apply)
        row.addWidget(self.btn_close)
        layout.addLayout(row)

        self._run(dry_run=True)

    # -- worker plumbing ---------------------------------------------------

    def _busy(self, busy: bool):
        self.btn_scan.setEnabled(not busy)
        self.btn_close.setEnabled(not busy)
        self.btn_apply.setEnabled(not busy and self._found > 0)

    def _run(self, dry_run: bool):
        if self.worker and self.worker.isRunning():
            return
        if not self.root.is_dir():
            self._append(f"No such folder: {self.root}", "#ff5555")
            return
        self.txt_log.clear()
        self._append("Scanning…" if dry_run else "Applying…")
        self._busy(True)
        self.worker = CleanupWorker(self.root, dry_run, self)
        self.worker.log.connect(lambda s: self._append(s))
        self.worker.error.connect(lambda s: self._append(s, "#ff5555"))
        self.worker.done.connect(lambda ok, stats: self._finished(ok, stats, dry_run))
        self.worker.start()

    def _finished(self, ok: bool, stats: dict, dry_run: bool):
        if ok:
            self._found = stats.get("trashed", 0)
            if not self._found:
                self._append("\nNothing to clean up.", "#55aa55")
            elif dry_run:
                self._append(
                    f"\nFound {stats['trashed']} notice graphic(s) across "
                    f"{stats['posts']} post(s); {stats['renamed']} file(s) would "
                    f"be renumbered.\nNothing has been changed yet.",
                )
            else:
                self._append(
                    f"\nMoved {stats['trashed']} file(s) to the Trash and "
                    f"renumbered {stats['renamed']}.", "#55aa55",
                )
                self._found = 0
        self._busy(False)

    def _confirm_apply(self):
        if QMessageBox.question(
            self, "Move to Trash?",
            f"Move {self._found} notice graphic(s) to the Trash and renumber "
            f"the affected posts?\n\nThe files go to your desktop Trash, so "
            f"this can be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        ) == QMessageBox.StandardButton.Yes:
            self._run(dry_run=False)

    def _append(self, message: str, color: str | None = None):
        cursor = self.txt_log.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        if not self.txt_log.document().isEmpty():
            cursor.insertBlock()
        fmt = QTextCharFormat()
        if color:
            fmt.setForeground(QColor(color))
        cursor.insertText(message, fmt)
        self.txt_log.setTextCursor(cursor)

    def done(self, result):
        # Every way out of a QDialog funnels through here — the Close button,
        # the window manager's X, and Escape, which bypasses the disabled
        # button entirely. Qt aborts the process if a running QThread is
        # destroyed, so the worker has to be stopped and joined on all of them.
        if self.worker and self.worker.isRunning():
            self.worker.cancel()
            self.worker.wait()
        super().done(result)


# ===========================================================================
# Main window
# ===========================================================================

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"Poipiku Downloader {pk.VERSION}")
        self.resize(1100, 850)
        self.worker: DownloadWorker | None = None
        self.checker: LoginChecker | None = None
        self._preview_pixmap: QPixmap | None = None
        self._session_passwords: list[str] = []

        self._build_menu()
        self._build_ui()
        self._load_settings()
        self._refresh_login()

    # -- construction ------------------------------------------------------

    def _build_menu(self):
        file_menu = self.menuBar().addMenu("&File")
        act_login = QAction("Log in to Poipiku…", self)
        act_login.triggered.connect(self._open_login)
        act_cookies = QAction("Import cookies.txt…", self)
        act_cookies.triggered.connect(self._import_cookies)
        act_logout = QAction("Log out", self)
        act_logout.triggered.connect(self._logout)
        act_quit = QAction("Quit", self)
        act_quit.triggered.connect(self.close)
        for act in (act_login, act_cookies, act_logout):
            file_menu.addAction(act)
        file_menu.addSeparator()
        file_menu.addAction(act_quit)

        pw_menu = self.menuBar().addMenu("&Passwords")
        act_book = QAction("Show remembered passwords…", self)
        act_book.triggered.connect(self._show_book)
        act_add = QAction("Add a password to the book…", self)
        act_add.triggered.connect(self._add_password)
        act_load = QAction("Load a locked_*.json…", self)
        act_load.triggered.connect(self._load_locked)
        act_forget = QAction("Forget all passwords", self)
        act_forget.triggered.connect(self._forget_passwords)
        for act in (act_book, act_add, act_load, act_forget):
            pw_menu.addAction(act)

        tools_menu = self.menuBar().addMenu("&Tools")
        act_clean = QAction("Clean up gate notice graphics…", self)
        act_clean.setToolTip(
            "Find R-18 / warning / follower notice graphics saved as art by "
            "older runs, move them to the Trash and fix the numbering."
        )
        act_clean.triggered.connect(self._clean_placeholders)
        act_open_out = QAction("Open output folder", self)
        act_open_out.triggered.connect(self._open_output)
        for act in (act_clean, act_open_out):
            tools_menu.addAction(act)

        help_menu = self.menuBar().addMenu("&Help")
        act_about = QAction("About", self)
        act_about.triggered.connect(self._about)
        help_menu.addAction(act_about)

    def _build_ui(self):
        central = QWidget(self)
        root = QVBoxLayout(central)

        # -- session -------------------------------------------------------
        session_box = QGroupBox("Session", self)
        session_row = QHBoxLayout(session_box)
        self.lbl_session = QLabel("Checking…", self)
        self.btn_login = QPushButton("Log in", self)
        self.btn_login.clicked.connect(self._open_login)
        session_row.addWidget(self.lbl_session, 1)
        session_row.addWidget(self.btn_login)
        root.addWidget(session_box)

        # -- targets -------------------------------------------------------
        target_box = QGroupBox(
            "Targets — one per line (user id, profile URL, @handle, or a single post URL)",
            self,
        )
        target_layout = QVBoxLayout(target_box)
        self.txt_targets = QPlainTextEdit(self)
        self.txt_targets.setPlaceholderText(
            "1234567\nhttps://poipiku.com/1234567/\n@handle\n"
            "https://poipiku.com/1234567/1234.html   ← just this post"
        )
        self.txt_targets.setMaximumHeight(90)
        target_layout.addWidget(self.txt_targets)
        root.addWidget(target_box)

        # -- options -------------------------------------------------------
        options_box = QGroupBox("Options", self)
        form = QFormLayout(options_box)

        self.sp_pages = QSpinBox(self)
        self.sp_pages.setRange(0, 999)
        self.sp_pages.setSpecialValueText("all")
        form.addRow("Listing pages:", self.sp_pages)

        self.ed_tag = QLineEdit(self)
        self.ed_tag.setPlaceholderText("optional — only posts with this tag")
        form.addRow("Tag filter:", self.ed_tag)

        self.sp_limit = QSpinBox(self)
        self.sp_limit.setRange(0, 99999)
        self.sp_limit.setSpecialValueText("no limit")
        form.addRow("Max posts:", self.sp_limit)

        form.addRow("Request delay:", self._build_delay_widget())

        self.sp_image_delay = QDoubleSpinBox(self)
        self.sp_image_delay.setRange(0.0, 30.0)
        self.sp_image_delay.setSingleStep(0.1)
        self.sp_image_delay.setDecimals(2)
        self.sp_image_delay.setSuffix(" s")
        self.sp_image_delay.setValue(pk.DEFAULT_IMAGE_DELAY)
        self.sp_image_delay.setToolTip(
            "Pause between individual image downloads from the CDN.\n"
            "Separate from the page delay above, which robots.txt governs."
        )
        form.addRow("Image delay:", self.sp_image_delay)

        self.chk_original = QCheckBox("Download original resolution when logged in", self)
        self.chk_original.setChecked(True)
        self.chk_original.setToolTip(
            "Originals are fetched through the site's detail view.\n"
            "R-18 posts have none available and stay at 640px."
        )
        form.addRow("", self.chk_original)

        self.chk_skip = QCheckBox(
            "Skip files already on disk (uncheck to re-download everything)", self
        )
        self.chk_skip.setChecked(True)
        self.chk_skip.setToolTip("Unchecking this is the --redownload option.")
        form.addRow("", self.chk_skip)

        self.chk_folder = QCheckBox("One subfolder per artist", self)
        self.chk_folder.setChecked(True)
        self.chk_folder.setToolTip("Unchecking this is the --flat option.")
        form.addRow("", self.chk_folder)

        self.chk_all_posts = QCheckBox(
            "Post URLs download the whole artist instead of just that post", self
        )
        self.chk_all_posts.setToolTip(
            "Normally a line naming one submission downloads only that\n"
            "submission. Tick this to treat it as the artist it belongs to.\n"
            "This is the --all-posts option."
        )
        form.addRow("", self.chk_all_posts)
        root.addWidget(options_box)

        # -- passwords -----------------------------------------------------
        pw_box = QGroupBox("Passwords", self)
        pw_form = QFormLayout(pw_box)
        self.ed_passwords = QLineEdit(self)
        self.ed_passwords.setPlaceholderText("extra passwords to try, comma separated")
        pw_form.addRow("Always try:", self.ed_passwords)
        self.chk_ask = QCheckBox(
            "Ask me when a post can't be unlocked automatically", self
        )
        self.chk_ask.setChecked(True)
        self.chk_ask.setToolTip(
            "Plain-text passwords are read from the description automatically.\n"
            "Puzzle and keyword passwords cannot be — this prompts you once,\n"
            "then reuses the answer for the rest of that artist's posts."
        )
        pw_form.addRow("", self.chk_ask)
        root.addWidget(pw_box)

        # -- output --------------------------------------------------------
        out_box = QGroupBox("Output folder", self)
        out_row = QHBoxLayout(out_box)
        self.ed_output = QLineEdit(str(pk.DEFAULT_DOWNLOAD_DIR), self)
        btn_browse = QPushButton("Browse…", self)
        btn_browse.clicked.connect(self._browse)
        out_row.addWidget(self.ed_output, 1)
        out_row.addWidget(btn_browse)
        root.addWidget(out_box)

        # -- actions -------------------------------------------------------
        action_row = QHBoxLayout()
        self.btn_start = QPushButton("Start", self)
        self.btn_start.clicked.connect(self._start)
        self.btn_cancel = QPushButton("Cancel", self)
        self.btn_cancel.setEnabled(False)
        self.btn_cancel.clicked.connect(self._cancel)
        action_row.addWidget(self.btn_start)
        action_row.addWidget(self.btn_cancel)
        root.addLayout(action_row)

        # -- progress ------------------------------------------------------
        progress_box = QGroupBox("Progress", self)
        progress_layout = QVBoxLayout(progress_box)
        self.bar_total = QProgressBar(self)
        self.lbl_total = QLabel("Idle", self)
        self.bar_file = QProgressBar(self)
        self.lbl_file = QLabel("", self)
        for widget in (self.bar_total, self.lbl_total, self.bar_file, self.lbl_file):
            progress_layout.addWidget(widget)
        root.addWidget(progress_box)

        # -- preview + log -------------------------------------------------
        splitter = QSplitter(Qt.Orientation.Horizontal, self)
        splitter.setChildrenCollapsible(False)

        preview_box = QGroupBox("Preview", self)
        preview_layout = QVBoxLayout(preview_box)
        self.lbl_preview = QLabel("No image yet", self)
        self.lbl_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_preview.setMinimumSize(200, 200)
        preview_layout.addWidget(self.lbl_preview)

        log_box = QGroupBox("Log", self)
        log_layout = QVBoxLayout(log_box)
        self.txt_log = QTextEdit(self)
        self.txt_log.setReadOnly(True)
        self.txt_log.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap)
        self.txt_log.setStyleSheet("font-family: monospace; font-size: 11px;")
        log_layout.addWidget(self.txt_log)

        splitter.addWidget(preview_box)
        splitter.addWidget(log_box)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 7)
        self.splitter = splitter
        root.addWidget(splitter, 1)

        self.setCentralWidget(central)
        self.statusBar().showMessage("Ready")

    def _build_delay_widget(self) -> QWidget:
        widget = QWidget(self)
        row = QHBoxLayout(widget)
        row.setContentsMargins(0, 0, 0, 0)

        self.cb_delay = QComboBox(self)
        self.cb_delay.addItems(["Fixed", "Variable"])
        self.cb_delay.setCurrentIndex(1)
        self.cb_delay.currentTextChanged.connect(self._on_delay_type)

        self.sp_delay_fixed = QDoubleSpinBox(self)
        self.sp_delay_fixed.setRange(0.0, 60.0)
        self.sp_delay_fixed.setValue(pk.DEFAULT_DELAY_MIN)
        self.sp_delay_min = QDoubleSpinBox(self)
        self.sp_delay_min.setRange(0.0, 60.0)
        self.sp_delay_min.setValue(pk.DEFAULT_DELAY_MIN)
        self.lbl_delay_to = QLabel("to", self)
        self.sp_delay_max = QDoubleSpinBox(self)
        self.sp_delay_max.setRange(0.0, 60.0)
        self.sp_delay_max.setValue(pk.DEFAULT_DELAY_MAX)

        for widget_ in (self.cb_delay, self.sp_delay_fixed, self.sp_delay_min,
                        self.lbl_delay_to, self.sp_delay_max):
            row.addWidget(widget_)
        row.addWidget(QLabel("s", self))
        row.addStretch(1)
        note = QLabel("robots.txt asks for 5s", self)
        note.setStyleSheet("color: gray;")
        row.addWidget(note)

        self._on_delay_type(self.cb_delay.currentText())
        return widget

    def _on_delay_type(self, mode: str):
        fixed = mode == "Fixed"
        self.sp_delay_fixed.setVisible(fixed)
        for widget in (self.sp_delay_min, self.lbl_delay_to, self.sp_delay_max):
            widget.setVisible(not fixed)

    # -- session -----------------------------------------------------------

    def _refresh_login(self):
        if self.checker and self.checker.isRunning():
            return
        self.lbl_session.setText("Checking session…")
        self.checker = LoginChecker(self)
        self.checker.checked.connect(self._on_login_checked)
        self.checker.start()

    def _on_login_checked(self, logged_in: bool, who: str):
        if logged_in:
            self.lbl_session.setText(
                f"✓ Logged in{f' (uid {who})' if who else ''} — "
                f"follower-only posts and original resolution available"
            )
            self.btn_login.setText("Re-login")
        else:
            self.lbl_session.setText(
                "✗ Not logged in — follower-only posts and original "
                "resolution will be unavailable"
            )
            self.btn_login.setText("Log in")

    def _open_login(self):
        if not webengine_installed():
            QMessageBox.warning(self, "QtWebEngine missing", WEBENGINE_HINT)
            return
        try:
            dialog = LoginDialog(self)
        except ImportError as exc:
            # Installed but unloadable — a real fault, not a missing package.
            QMessageBox.critical(self, "Login window unavailable", str(exc))
            return
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._log(f"Stored {len(dialog.cookies)} session cookies.")
            self._refresh_login()

    def _import_cookies(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Select cookies.txt", str(Path.home()), "Cookies (*.txt);;All files (*)"
        )
        if not path:
            return
        try:
            cookies = pk.cookies_from_txt(path)
        except Exception as exc:
            QMessageBox.critical(self, "Import failed", str(exc))
            return
        if not cookies:
            QMessageBox.warning(
                self, "No cookies",
                "That file has no poipiku.com cookies. Export them while "
                "logged in to Poipiku.",
            )
            return
        pk.save_cookies(cookies)
        self._log(f"Imported {len(cookies)} cookies from {path}.")
        self._refresh_login()

    def _logout(self):
        pk.clear_cookies()
        self._log("Session cleared.")
        self._refresh_login()

    # -- tools -------------------------------------------------------------

    def _output_dir(self) -> Path:
        return Path(
            self.ed_output.text().strip() or str(pk.DEFAULT_DOWNLOAD_DIR)
        ).expanduser()

    def _clean_placeholders(self):
        if self.worker and self.worker.isRunning():
            QMessageBox.information(
                self, "Busy",
                "A download is running. Let it finish or cancel it first — "
                "the cleanup renames files the download may be writing.",
            )
            return
        root = self._output_dir()
        if not root.is_dir():
            QMessageBox.warning(self, "No such folder", f"{root} does not exist.")
            return
        CleanupDialog(root, self).exec()

    def _open_output(self):
        root = self._output_dir()
        if not root.is_dir():
            QMessageBox.warning(self, "No such folder", f"{root} does not exist.")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(root)))

    # -- password book -----------------------------------------------------

    def _show_book(self):
        book = pk.PasswordBook()
        lines = [f"Global: {', '.join(book.global_list) or '(none)'}", ""]
        for uid, pool in sorted(book.by_artist.items()):
            lines.append(f"Artist {uid}: {', '.join(pool)}")
        lines += ["", f"{len(book.by_post)} post-specific password(s) remembered.",
                  "", f"Stored in {pk.PASSWORD_BOOK_FILE}"]
        QMessageBox.information(self, "Remembered passwords", "\n".join(lines))

    def _add_password(self):
        password, ok = QInputDialog.getText(
            self, "Add password",
            "Password to try on every locked post from now on:"
        )
        if ok and password.strip():
            book = pk.PasswordBook()
            book.add_global(password.strip())
            self._log(f"Added '{password.strip()}' to the global password book.")

    def _load_locked(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Select a locked_*.json", self.ed_output.text(), "JSON (*.json)"
        )
        if not path:
            return
        try:
            added = pk.apply_locked_file(path, pk.PasswordBook())
        except Exception as exc:
            QMessageBox.critical(self, "Load failed", str(exc))
            return
        QMessageBox.information(
            self, "Loaded", f"Remembered {added} password(s) from that file."
        )

    def _forget_passwords(self):
        confirm = QMessageBox.question(
            self, "Forget passwords",
            "Erase every remembered password? Puzzle passwords would have to "
            "be solved again."
        )
        if confirm == QMessageBox.StandardButton.Yes:
            pk.PASSWORD_BOOK_FILE.unlink(missing_ok=True)
            self._log("Password book erased.")

    # -- run ---------------------------------------------------------------

    def _browse(self):
        path = QFileDialog.getExistingDirectory(
            self, "Output folder", self.ed_output.text()
        )
        if path:
            self.ed_output.setText(path)

    def _start(self):
        targets = [
            line.strip()
            for line in self.txt_targets.toPlainText().splitlines()
            if line.strip()
        ]
        if not targets:
            QMessageBox.warning(self, "No artists", "Add at least one artist.")
            return

        if self.cb_delay.currentText() == "Fixed":
            delay_min = delay_max = self.sp_delay_fixed.value()
        else:
            delay_min = self.sp_delay_min.value()
            delay_max = max(self.sp_delay_max.value(), delay_min)

        options = {
            "output": self.ed_output.text().strip() or str(pk.DEFAULT_DOWNLOAD_DIR),
            "pages": self.sp_pages.value(),
            "tag": self.ed_tag.text().strip(),
            "limit": self.sp_limit.value(),
            "delay_min": delay_min,
            "delay_max": delay_max,
            "image_delay": self.sp_image_delay.value(),
            "original": self.chk_original.isChecked(),
            "skip_existing": self.chk_skip.isChecked(),
            "per_artist": self.chk_folder.isChecked(),
            "all_posts": self.chk_all_posts.isChecked(),
            "ask": self.chk_ask.isChecked(),
            "passwords": [
                p.strip() for p in self.ed_passwords.text().split(",") if p.strip()
            ] + self._session_passwords,
        }
        self._save_settings(options, targets)

        self.txt_log.clear()
        self.bar_total.setValue(0)
        self.bar_file.setValue(0)
        self.btn_start.setEnabled(False)
        self.btn_cancel.setEnabled(True)
        self.statusBar().showMessage("Downloading…")

        self.worker = DownloadWorker(targets, options, self)
        self.worker.log.connect(self._log)
        self.worker.error.connect(self._log_error)
        self.worker.progress.connect(self._on_progress)
        self.worker.file_progress.connect(self._on_file_progress)
        self.worker.preview.connect(self._update_preview)
        self.worker.password_needed.connect(self._on_password_needed)
        self.worker.done.connect(self._on_done)
        self.worker.start()

    def _cancel(self):
        if self.worker:
            self.worker.cancel()
            self.statusBar().showMessage("Cancelling…")

    def _on_password_needed(self, url: str, description: str, tried: list):
        dialog = PasswordPromptDialog(url, description, tried, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            password = dialog.field.text().strip()
            if password and dialog.remember.isChecked():
                pk.PasswordBook().add_global(password)
                self._session_passwords.append(password)
            self.worker.provide_password(password)
        else:
            self.worker.provide_password(None)

    def _on_progress(self, done: int, total: int):
        self.bar_total.setMaximum(max(total, 1))
        self.bar_total.setValue(done)
        self.lbl_total.setText(f"{done} / {total} posts")

    def _on_file_progress(self, name: str, done: int, total: int):
        if total > 0:
            self.bar_file.setMaximum(total)
            self.bar_file.setValue(done)
            self.lbl_file.setText(f"{name} — {done / 1024:.0f} / {total / 1024:.0f} KB")
        else:
            self.bar_file.setRange(0, 0)
            self.lbl_file.setText(f"{name} — {done / 1024:.0f} KB")

    def _on_done(self, success: bool, message: str):
        self.btn_start.setEnabled(True)
        self.btn_cancel.setEnabled(False)
        self.bar_file.setRange(0, 100)
        self.bar_file.setValue(0)
        self.statusBar().showMessage(message)
        if success:
            self._log(message)
        else:
            self._log_error(message) if message != "Cancelled." else self._log(message)

    # -- log + preview -----------------------------------------------------

    def _append_log(self, message: str, color: str | None = None):
        """
        Append one line to the log.

        Not via QTextEdit.append(): that guesses whether its argument is HTML,
        and guesses wrong in both directions — an escaped message came out as a
        literal `&#x27;`, while an unescaped one would lose anything that looked
        like a tag. Writing through the cursor makes plain text plain and colour
        a character format, with no markup in between.
        """
        cursor = self.txt_log.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        if not self.txt_log.document().isEmpty():
            cursor.insertBlock()
        if color:
            fmt = QTextCharFormat()
            fmt.setForeground(QColor(color))
            cursor.insertText(message, fmt)
        else:
            cursor.insertText(message, QTextCharFormat())
        self.txt_log.setTextCursor(cursor)

    def _log(self, message: str):
        self._append_log(message)

    def _log_error(self, message: str):
        self._append_log(message, "#ff5555")

    def _update_preview(self, path: str):
        pixmap = QPixmap(path)
        if pixmap.isNull():
            self.lbl_preview.setText(Path(path).name)
            self._preview_pixmap = None
            return
        self._preview_pixmap = pixmap
        self._rescale_preview()

    def _rescale_preview(self):
        if self._preview_pixmap is None:
            return
        self.lbl_preview.setPixmap(self._preview_pixmap.scaled(
            self.lbl_preview.size(),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        ))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._rescale_preview()

    def showEvent(self, event):
        super().showEvent(event)
        screen = QApplication.primaryScreen()
        if screen and screen.size().height() > 1080:
            self.splitter.setStretchFactor(0, 1)
            self.splitter.setStretchFactor(1, 1)

    # -- settings ----------------------------------------------------------

    def _load_settings(self):
        cfg = pk.load_config()
        if not cfg.has_section("last_run"):
            return
        last = cfg["last_run"]
        self.txt_targets.setPlainText(last.get("targets", "").replace("|", "\n"))
        self.ed_output.setText(last.get("output", str(pk.DEFAULT_DOWNLOAD_DIR)))
        self.ed_tag.setText(last.get("tag", ""))
        self.ed_passwords.setText(last.get("passwords", ""))
        self.sp_pages.setValue(int(last.get("pages", "0")))
        self.sp_limit.setValue(int(last.get("limit", "0")))
        self.chk_original.setChecked(last.get("original", "True") == "True")
        self.chk_skip.setChecked(last.get("skip_existing", "True") == "True")
        self.chk_folder.setChecked(last.get("per_artist", "True") == "True")
        self.chk_all_posts.setChecked(last.get("all_posts", "False") == "True")
        self.chk_ask.setChecked(last.get("ask", "True") == "True")
        self.sp_delay_min.setValue(float(last.get("delay_min", pk.DEFAULT_DELAY_MIN)))
        self.sp_delay_max.setValue(float(last.get("delay_max", pk.DEFAULT_DELAY_MAX)))
        self.sp_image_delay.setValue(
            float(last.get("image_delay", pk.DEFAULT_IMAGE_DELAY))
        )

    def _save_settings(self, options: dict, targets: list[str]):
        pk.save_settings("last_run", {
            "targets": "|".join(targets),
            "output": options["output"],
            "tag": options["tag"],
            "passwords": self.ed_passwords.text().strip(),
            "pages": options["pages"],
            "limit": options["limit"],
            "original": options["original"],
            "skip_existing": options["skip_existing"],
            "per_artist": options["per_artist"],
            "all_posts": options["all_posts"],
            "ask": options["ask"],
            "delay_min": options["delay_min"],
            "delay_max": options["delay_max"],
            "image_delay": options["image_delay"],
        })

    def _about(self):
        QMessageBox.about(
            self, "About",
            f"<b>Poipiku Downloader {pk.VERSION}</b><br><br>"
            "Downloads images from Poipiku artists, unlocking password-gated "
            "posts by reading the password out of the post description.<br><br>"
            "Follower-only posts and original-resolution images need a "
            "logged-in session (File → Log in to Poipiku…).<br><br>"
            f"Config: {pk.CONFIG_DIR}<br>"
            "Poipiku asks crawlers for a 5 second delay; please keep it.<br><br>"
            "Respect each artist's terms — many mark their work "
            "'no AI training, no reposting'."
        )

    def closeEvent(self, event):
        if self.worker and self.worker.isRunning():
            self.worker.cancel()
            self.worker.wait(3000)
        # The session check has no cancel — it is a single request with a 30 s
        # timeout — but Qt aborts the process if a running QThread is destroyed,
        # so closing the window during the startup check has to wait it out.
        if self.checker and self.checker.isRunning():
            self.checker.wait(31000)
        super().closeEvent(event)


def main() -> int:
    # Chromium logs TLS handshake failures from third-party assets on X's login
    # page at ERROR level, several per visit, none of them ours. Leave FATAL
    # visible. setdefault so `QTWEBENGINE_CHROMIUM_FLAGS=… ./run-gui.fish` wins.
    os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--log-level=3")

    # QtWebEngine may only be imported before a QApplication exists, unless the
    # app opts into a shared GL context first. LoginDialog imports it lazily, so
    # without this the login window fails with an ImportError that reads as if
    # the package were missing. Harmless when it really is missing.
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts, True)
    app = QApplication(sys.argv)
    app.setApplicationName("Poipiku Downloader")
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
