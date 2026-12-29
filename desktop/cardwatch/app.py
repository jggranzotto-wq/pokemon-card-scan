"""CardWatch window: pick a region, watch it, and price the card that stays in frame."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import replace

import cv2
import numpy as np
from PySide6.QtCore import QPoint, QRect, QRunnable, QSize, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QKeySequence, QPainter, QPen, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from . import __version__
from .capture import RegionCapture, list_windows
from .cards import CardIndex, CatalogCard, load_index
from .catalog import refresh_card_price, sync_catalog, sync_tcgdex_languages
from .collection_client import add_to_collection
from .collection_store import add_card as add_local_card
from .collection_view import CollectionWindow
from .config import catalog_path, data_dir, env_is_set, load_config, runtime_env, save_config, setting
from .coords import current_monitors, describe_monitors, logical_rect_to_physical, region_on_a_monitor
from .detect import draw_detection, quad_stats
from .features import decode_image
from .hotkeys import HotkeyBridge, start_windows_hotkeys
from .http_util import get_bytes
from .identify import FrameMatch, WatchSession, _name_agrees
from .worker import start_worker
from .ocr import ocr_engine_status, sharpness
from .manual_lock import ManualLock
from .panel import PricePanel, _worth_showing
from .pricing import fetch_usd_cad, quote_collectr

log = logging.getLogger("cardwatch")


def bgr_to_qimage(bgr: np.ndarray) -> QImage:
    rgb = np.ascontiguousarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
    height, width, channels = rgb.shape
    image = QImage(rgb.data, width, height, channels * width, QImage.Format_RGB888)
    return image.copy()


class RegionSelector(QWidget):
    chosen = Signal(int, int, int, int)

    def __init__(self) -> None:
        super().__init__()
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        # virtualGeometry includes monitors left of the primary, whose x is negative.
        screen = QApplication.primaryScreen()
        geo = screen.virtualGeometry() if screen is not None else QRect()
        if geo.isNull():
            for item in QApplication.screens():
                geo = geo.united(item.geometry())
        self.setGeometry(geo)
        log.info("region overlay logical %s,%s %sx%s", geo.x(), geo.y(), geo.width(), geo.height())
        self._origin: QPoint | None = None
        self._current: QPoint | None = None
        self.setCursor(Qt.CrossCursor)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self._origin = event.position().toPoint()
            self._current = self._origin
            self.update()

    def mouseMoveEvent(self, event) -> None:
        if self._origin is not None:
            self._current = event.position().toPoint()
            self.update()

    def mouseReleaseEvent(self, event) -> None:
        if self._origin is None:
            return
        rect = QRect(self._origin, event.position().toPoint()).normalized()
        self._origin = None
        if rect.width() < 40 or rect.height() < 40:
            self.close()
            return
        top_left = self.mapToGlobal(rect.topLeft())
        logical = (top_left.x(), top_left.y(), rect.width(), rect.height())
        monitors = current_monitors()
        physical = logical_rect_to_physical(*logical, monitors)
        log.info(
            "region selected logical=%s,%s %sx%s physical=%s,%s %sx%s monitors: %s",
            *logical,
            *physical,
            describe_monitors(monitors),
        )
        self.chosen.emit(*physical)
        self.close()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key_Escape:
            self.close()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(0, 0, 0, 90))
        painter.setPen(QColor(255, 255, 255))
        painter.drawText(24, 36, "Drag around the video. Release to watch that region. Esc cancels.")
        if self._origin is not None and self._current is not None:
            rect = QRect(self._origin, self._current).normalized()
            painter.setCompositionMode(QPainter.CompositionMode_Clear)
            painter.fillRect(rect, Qt.transparent)
            painter.setCompositionMode(QPainter.CompositionMode_SourceOver)
            painter.setPen(QPen(QColor(80, 220, 140), 2))
            painter.drawRect(rect)


class SettingsDialog(QDialog):
    def __init__(self, config: dict, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("CardWatch settings")
        self.fields: dict[str, QLineEdit] = {}
        form = QFormLayout(self)
        notes = {
            "pokemon_tcg_api_key": "Optional pokemontcg.io key for higher limits.",
            "collectr_api_key": "Optional. Official Collectr API key. Leave empty to stay Not connected.",
            "collectr_api_base": "Collectr API host from their docs.",
            "collection_api_origin": "Existing tracker, for example the hosted web app.",
            "collection_password": "COLLECTION_PASSWORD for that tracker.",
            "usd_cad_rate": "Optional. Leave empty to use Frankfurter.",
        }
        for key, label in (
            ("pokemon_tcg_api_key", "pokemontcg.io key"),
            ("collectr_api_key", "Collectr API key"),
            ("collectr_api_base", "Collectr API base"),
            ("collection_api_origin", "Collection URL"),
            ("collection_password", "Collection password"),
            ("usd_cad_rate", "USD to CAD override"),
        ):
            edit = QLineEdit()
            if "key" in key or "password" in key:
                edit.setEchoMode(QLineEdit.Password)
            edit.setText("" if env_is_set(key) else str(config.get(key) or ""))
            edit.setPlaceholderText("Using environment variable" if env_is_set(key) else notes[key])
            self.fields[key] = edit
            form.addRow(label, edit)
        self.save_capture = QCheckBox("Save last capture to last_capture.png")
        self.save_capture.setChecked(bool(config.get("save_last_capture", True)))
        for key, label, default in (
            ("hotkey_scan", "Scan key", "F8"),
            ("hotkey_watch", "Watch key", "F9"),
            ("hotkey_unlock", "Unlock key", "F10"),
        ):
            edit = QLineEdit(str(config.get(key) or default))
            edit.setPlaceholderText("Example: Ctrl+Shift+F10. Restart to apply the global key.")
            self.fields[key] = edit
            form.addRow(label, edit)
        form.addRow(self.save_capture)
        form.addRow(QLabel("Keys stay in your user config or environment. They are not written into the app."))
        form.addRow(QLabel("Gemini vision uses GEMINI_API_KEY or gemini_api_key in config.json."))
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def values(self) -> dict:
        output = {}
        for key, edit in self.fields.items():
            if env_is_set(key) and not edit.text().strip():
                continue
            output[key] = edit.text().strip()
        output["save_last_capture"] = self.save_capture.isChecked()
        return output


def clamp_window_rect(rect: QRect, available: QRect, minimum: QSize) -> QRect:
    """Fit a window to one screen. Size stays at most the available area, at least `minimum`."""
    width = max(minimum.width(), min(rect.width(), available.width()))
    height = max(minimum.height(), min(rect.height(), available.height()))
    width = min(width, available.width())
    height = min(height, available.height())
    x = min(max(rect.x(), available.left()), available.right() - width + 1)
    y = min(max(rect.y(), available.top()), available.bottom() - height + 1)
    return QRect(x, y, width, height)


def screen_available_for(rect: QRect) -> QRect:
    best: QRect | None = None
    best_area = -1
    for screen in QApplication.screens():
        area_rect = screen.availableGeometry().intersected(rect)
        area = area_rect.width() * area_rect.height()
        if area > best_area:
            best = screen.availableGeometry()
            best_area = area
    if best is None or best_area <= 0:
        screen = QApplication.primaryScreen()
        if screen is not None:
            return screen.availableGeometry()
        return QRect(0, 0, 1280, 800)
    return best


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"CardWatch {__version__}")
        self.setMinimumSize(800, 600)
        self._layout_ready = False
        self.config = load_config()
        self.index = self._load_index()
        self.session = WatchSession()
        self.index_lock = threading.Lock()
        self.capture: RegionCapture | None = None
        self.stop_event = threading.Event()
        self.watch_thread: threading.Thread | None = None
        self.worker_process = None
        self.worker_commands = None
        self.worker_results = None
        self.running = False
        self.frozen = False
        self.force = False
        self._ticks = 0
        self.user_override = False
        self.manual = ManualLock()
        self._preview = None
        self._match: FrameMatch | None = None
        self._event = "hold"
        self._state_lock = threading.Lock()
        self._syncing = False
        self._sync_message = ""
        self._notice = ""
        self._notice_until = 0.0
        self._pending_quote = None
        self._pending_price: CatalogCard | None = None
        self._pending_image = None
        self._pending_index: CardIndex | None = None
        self._pending_fx = None
        self._region: tuple[int, int, int, int] | None = None
        self._quote_token = 0
        self._scan_hotkey_at = 0.0
        self._fx_rate = None
        self._fx_label = ""
        self._fx_at = 0.0

        self.preview = QLabel("Choose a region, then start watching.")
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setMinimumSize(240, 100)
        self.preview.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.preview.setStyleSheet("background:#101218;color:#c5c8d0;")
        self.panel = PricePanel()
        self.panel.set_edition(str(self.config.get("edition") or "unlimited"))
        self.panel.edition_changed.connect(self._save_edition)
        self.panel.bind_index(self.index)
        self.panel.manual_card.connect(self._manual_card)
        self.panel.unlock_clicked.connect(self._unlock)
        self.panel.needs_collectr.connect(self._queue_collectr)
        self.panel.add_clicked.connect(self._add_to_collection)

        self.catalog_label = QLabel(self._catalog_text())
        from .gemini import ai_match_status

        self.ai_label = QLabel(ai_match_status())
        self.watch_button = QPushButton("Start watching")
        self.watch_button.clicked.connect(self._toggle)
        self.region_button = QPushButton("Select region")
        self.region_button.clicked.connect(self._select_region)
        self.window_button = QPushButton("Select window")
        self.window_button.clicked.connect(self._select_window)
        self.freeze_button = QPushButton("Freeze / scan (F8)")
        self.freeze_button.clicked.connect(self._force)
        self.resume_button = QPushButton("Resume live")
        self.resume_button.clicked.connect(self._resume)
        self.catalog_button = QPushButton("Download catalog")
        self.catalog_button.clicked.connect(lambda: self._start_sync(None))
        self.recent_button = QPushButton("Recent sets only")
        self.recent_button.clicked.connect(self._sync_recent)
        self.settings_button = QPushButton("Settings")
        self.settings_button.clicked.connect(self._settings)
        self.collection_button = QPushButton("Collection")
        self.collection_button.clicked.connect(self._open_collection)

        for button in (
            self.region_button,
            self.window_button,
            self.watch_button,
            self.freeze_button,
            self.resume_button,
            self.catalog_button,
            self.recent_button,
            self.settings_button,
            self.collection_button,
        ):
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        bar = QVBoxLayout()
        bar.setSpacing(4)
        top_row = QHBoxLayout()
        bottom_row = QHBoxLayout()
        for button in (self.region_button, self.window_button, self.watch_button, self.freeze_button):
            top_row.addWidget(button)
        for button in (self.resume_button, self.catalog_button, self.collection_button, self.settings_button):
            bottom_row.addWidget(button)
        bottom_row.addWidget(self.recent_button)
        bar.addLayout(top_row)
        bar.addLayout(bottom_row)
        self.quick = QLabel("F8 freeze/scan · F9 watch · F10 unlock. Global on Windows.")
        self.quick.setWordWrap(True)

        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(8, 8, 8, 8)
        left_layout.setSpacing(6)
        left_layout.addLayout(bar)
        left_layout.addWidget(self.catalog_label)
        left_layout.addWidget(self.ai_label)
        left_layout.addWidget(self.quick)
        left_layout.addWidget(self.preview, 3)
        left_layout.addWidget(self.panel.candidate_panel, 2)

        splitter = QSplitter()
        splitter.setObjectName("mainSplitter")
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(left)
        splitter.addWidget(self.panel)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        splitter.splitterMoved.connect(lambda *_args: self._remember_layout())
        left.setMinimumWidth(360)
        self.panel.setMinimumWidth(320)
        self.splitter = splitter
        self.setCentralWidget(splitter)
        self.setStyleSheet(
            "QMainWindow{background:#12141a;color:#e7e9ef;}"
            "QLabel{color:#e7e9ef;}"
            "QPushButton{padding:4px 8px;}"
            "QSplitter::handle{background:#2a2e3a;}"
        )

        QShortcut(QKeySequence(str(self.config.get("hotkey_scan") or "F8")), self, self._force)
        QShortcut(QKeySequence(str(self.config.get("hotkey_watch") or "F9")), self, self._toggle)
        QShortcut(QKeySequence(str(self.config.get("hotkey_unlock") or "F10")), self, self._unlock)
        QShortcut(QKeySequence("Ctrl+Shift+F8"), self, self._force)
        QShortcut(QKeySequence("Ctrl+Shift+F9"), self, self._toggle)
        QShortcut(QKeySequence("Ctrl+Shift+F10"), self, self._unlock)
        for rank in range(1, 10):
            QShortcut(QKeySequence(str(rank)), self, lambda rank=rank: self._pick_rank(rank))
        bridge = HotkeyBridge(self)
        bridge.force_scan.connect(self._force)
        bridge.toggle_watch.connect(self._toggle)
        bridge.unlock.connect(self._unlock)
        bridge.report.connect(self._hotkey_report)
        start_windows_hotkeys(
            bridge,
            {
                "scan": str(self.config.get("hotkey_scan") or "F8"),
                "watch": str(self.config.get("hotkey_watch") or "F9"),
                "unlock": str(self.config.get("hotkey_unlock") or "F10"),
            },
        )

        self._ocr_status = None
        threading.Thread(target=self._startup_background, name="cardwatch-startup", daemon=True).start()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._poll)
        self.timer.start(100)
        self._refresh_fx()
        monitors = current_monitors()
        log.info("monitors at startup: %s", describe_monitors(monitors))
        region = self.config.get("region")
        if isinstance(region, dict) and region.get("width"):
            left, top = int(region["left"]), int(region["top"])
            width, height = int(region["width"]), int(region["height"])
            log.info("saved region physical=%s,%s %sx%s", left, top, width, height)
            if region_on_a_monitor(left, top, width, height, monitors):
                self._apply_region(left, top, width, height, source="saved")
            else:
                log.warning("saved region is not inside a current monitor; asking to reselect")
                self._region = None
                self.config["region"] = None
                save_config({"region": None})
                QTimer.singleShot(0, self._ask_reselect)
        self._restore_layout()
        self._layout_ready = True

    def _startup_background(self) -> None:
        ok, ocr_label = ocr_engine_status()
        log.info(ocr_label)
        from .gemini import ensure_gemini
        from .embed import start_warmup

        status = ensure_gemini()
        start_warmup(self.index)
        from .catalog import start_price_backfill

        start_price_backfill(setting(self.config, "pokemon_tcg_api_key"))
        self._ocr_status = (ok, ocr_label, status)

    def _load_index(self) -> CardIndex:
        path = catalog_path()
        if not path.is_file():
            return CardIndex([], [])
        try:
            return load_index(str(path))
        except Exception:
            log.exception("could not load catalog")
            return CardIndex([], [])

    def _catalog_text(self) -> str:
        extra = f" · {self._sync_message}" if self._sync_message else ""
        return f"Catalog: {len(self.index)} cards{extra}"

    def _notify(self, text: str, seconds: float = 8.0) -> None:
        self._notice = text
        self._notice_until = time.time() + seconds

    def _env(self) -> dict[str, str]:
        return runtime_env(self.config)

    def _ask_reselect(self) -> None:
        QMessageBox.information(
            self,
            "Region",
            "The saved capture region is not on a current monitor. Select the region again.",
        )

    def _apply_region(self, left: int, top: int, width: int, height: int, source: str = "selected") -> None:
        self._region = (int(left), int(top), int(width), int(height))
        self.config["region"] = {"left": left, "top": top, "width": width, "height": height}
        save_config({"region": self.config["region"]})
        self.catalog_label.setText(f"{self._catalog_text()} · region {width}×{height}")
        log.info("region applied source=%s physical=%s,%s %sx%s", source, left, top, width, height)
        self._grab_once(force_log=True)

    def _grab_once(self, force_log: bool) -> None:
        if self._region is None:
            return
        try:
            capture = RegionCapture(*self._region)
            try:
                frame = capture.read()
            finally:
                capture.close()
        except Exception:
            log.exception("region preview grab")
            return
        self._remember_capture(frame, force_log=force_log)

    def _remember_capture(self, frame, force_log: bool) -> None:
        height, width = frame.shape[:2]
        if force_log:
            log.info("captured frame %sx%s from region %s", width, height, self._region)
        if not self.config.get("save_last_capture", True):
            return
        now = time.time()
        if not force_log and now - getattr(self, "_last_capture_at", 0.0) < 1.0:
            return
        self._last_capture_at = now
        path = data_dir() / "last_capture.png"
        try:
            cv2.imwrite(str(path), frame)
        except Exception:
            log.exception("could not write last_capture.png")

    def _select_region(self) -> None:
        self._selector = RegionSelector()
        self._selector.chosen.connect(self._apply_region)
        self._selector.show()

    def _select_window(self) -> None:
        windows = list_windows()
        if not windows:
            QMessageBox.information(
                self,
                "Select window",
                "Pick a window from this list on Windows. Elsewhere, use Select region around the video.",
            )
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Windows")
        listing = QListWidget()
        for title, left, top, width, height in windows:
            item = QListWidgetItem(f"{title}  ({width}×{height})")
            item.setData(Qt.UserRole, (left, top, width, height))
            listing.addItem(item)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout = QVBoxLayout(dialog)
        layout.addWidget(listing)
        layout.addWidget(buttons)
        if dialog.exec() == QDialog.Accepted and listing.currentItem() is not None:
            left, top, width, height = listing.currentItem().data(Qt.UserRole)
            log.info("window selected physical=%s,%s %sx%s", left, top, width, height)
            self._apply_region(left, top, width, height, source="window")

    def _toggle(self) -> None:
        log.info("hotkey watch toggle")
        if self.running:
            self.running = False
            self.watch_button.setText("Start watching")
            if self.worker_commands is not None:
                self.worker_commands.put(("run", False))
            return
        if self._region is None:
            QMessageBox.information(self, "Region", "Select the video region or a window first.")
            return
        if len(self.index) == 0:
            QMessageBox.information(self, "Catalog", "Download the card catalog before watching.")
            return
        self.running = True
        self.frozen = False
        self.watch_button.setText("Stop watching")
        self._ensure_thread()

    def _hotkey_report(self, text: str) -> None:
        log.info("hotkeys %s", text)
        self.quick.setText(text)
        if "failed" in text:
            self._notify(text, seconds=20)

    def _force(self) -> None:
        log.info("hotkey scan")
        if self._region is None:
            QMessageBox.information(self, "Region", "Select the video region or a window first.")
            return
        if len(self.index) == 0:
            QMessageBox.information(self, "Catalog", "Download the card catalog before scanning.")
            return
        self.force = True
        self.frozen = False
        self._scan_hotkey_at = time.monotonic()
        self.panel.name.setText("Scanning...")
        self._ensure_thread()

    def _resume(self) -> None:
        self.frozen = False
        self.user_override = False
        if self._region is not None and len(self.index):
            self.running = True
            self.watch_button.setText("Stop watching")
            self._ensure_thread()

    def _ensure_thread(self) -> None:
        if self.worker_process is not None and self.worker_process.is_alive():
            self._send_worker_state()
            return
        self.worker_process, self.worker_commands, self.worker_results = start_worker()
        self._send_worker_state()

    def _send_worker_state(self) -> None:
        if self.worker_commands is None:
            return
        path = catalog_path()
        self.worker_commands.put(("index", str(path) if path.is_file() else ""))
        if self._region is not None:
            self.worker_commands.put(("region", self._region))
        if self.force:
            self.worker_commands.put(("force", True))
            self.force = False
        elif self.frozen:
            self.worker_commands.put(("freeze", True))
        else:
            self.worker_commands.put(("run", self.running))

    def _loop(self) -> None:
        while not self.stop_event.is_set():
            region = self._region
            if region is None:
                time.sleep(0.1)
                continue
            if self.capture is not None and getattr(self, "_open_region", None) != region:
                self.capture.close()
                self.capture = None
            if self.capture is None:
                try:
                    self.capture = RegionCapture(*region)
                    self._open_region = region
                except Exception as error:
                    log.exception("screen capture")
                    self._notify(f"Screen capture failed: {error}")
                    time.sleep(0.5)
                    continue
            if not self.running and not self.force:
                time.sleep(0.05)
                continue
            if self.frozen and not self.force:
                time.sleep(0.05)
                continue
            force = self.force
            self.force = False
            self._ticks += 1
            started = time.perf_counter()
            try:
                frame = self.capture.read()
                self._remember_capture(frame, force_log=force)
                with self.index_lock:
                    index = self.index
                    # OCR on a forced scan and about once a second. Visual matching runs every frame.
                    # Read the name on every detected frame. A legible name is what stops a stale card staying up.
                    match, event = self.session.push(frame, index, ocr=True, force=force)
                    top = [
                        (item.card.id, round(item.distance, 3))
                        for item in (match.alternatives or [])[:3]
                    ]
                    log.info(
                        "scan %s sharp=%.0f ocr_crop=%s ocr_name=%r ocr_number=%r status=%s conf=%.2f top=%s",
                        quad_stats(match.detection, frame),
                        sharpness(frame) if frame is not None else 0,
                        match.ocr_crop or "-",
                        match.ocr_name,
                        match.ocr_number,
                        match.status,
                        match.confidence,
                        top,
                    )
                    from .gemini import last_scan_log

                    log.info(last_scan_log())
                color = (80, 220, 140) if match.status == "matched" else (80, 180, 255)
                preview = draw_detection(frame, match.detection, color)
            except Exception as error:
                log.exception("watch loop")
                self._notify(str(error))
                time.sleep(0.3)
                continue
            with self._state_lock:
                self._preview = preview
                self._match = match
                self._event = event
            if force:
                self.frozen = True
                self.running = False
            elapsed = time.perf_counter() - started
            time.sleep(max(0.0, 0.25 - elapsed))
        if self.capture is not None:
            self.capture.close()
            self.capture = None

    def _take_worker_result(self) -> None:
        if self.worker_results is None:
            return
        try:
            latest = self.worker_results.get_nowait()
        except Exception:
            return
        if latest[0] == "error":
            self._notify(str(latest[1]))
            return
        if latest[0] == "scanning":
            self.panel.name.setText("Scanning...")
            return
        _kind, match, event, jpeg, log_line = latest
        log.info(log_line)
        preview = None
        if jpeg:
            preview = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
        with self._state_lock:
            self._preview = preview
            self._match = match
            self._event = event

    def _poll(self) -> None:
        if self._notice and time.time() < self._notice_until:
            self.catalog_label.setText(self._notice)
        else:
            self.catalog_label.setText(self._catalog_text())
        if self._ocr_status is not None:
            ok, ocr_label, status = self._ocr_status
            self._ocr_status = None
            self.ai_label.setText(status)
            if not ok:
                self._notify(ocr_label, seconds=30)
                self.catalog_label.setStyleSheet("color:#ff8d8d;")
        if self.running:
            self.watch_button.setText("Stop watching")
        elif not self.frozen:
            self.watch_button.setText("Start watching")
        if self.worker_process is not None and not self.worker_process.is_alive() and (self.running or self.force):
            log.error("recognition worker died; restarting")
            self.worker_process = None
            self._ensure_thread()
        self._take_worker_result()
        with self._state_lock:
            preview = None if self._preview is None else self._preview
            match = self._match
            event = self._event
            quote = self._pending_quote
            self._pending_quote = None
            priced = self._pending_price
            self._pending_price = None
        if preview is not None:
            image = bgr_to_qimage(preview)
            pixmap = QPixmap.fromImage(image)
            self.preview.setPixmap(pixmap.scaled(self.preview.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))
        if self._pending_fx is not None:
            rate, label = self._pending_fx
            self._pending_fx = None
            self._fx_rate = rate
            self._fx_label = label
            self.panel.set_fx(rate, label)
        if self._pending_index is not None:
            with self.index_lock:
                self.index = self._pending_index
                self.session.reset()
            self.panel.bind_index(self.index)
            if self.worker_commands is not None:
                self.worker_commands.put(("index", str(catalog_path())))
            self._pending_index = None
            self.catalog_button.setEnabled(True)
            self.recent_button.setEnabled(True)
        image_pending = self._pending_image
        if image_pending and self.panel.card is not None and image_pending[0] == self.panel.card.id:
            qimage = image_pending[1]
            self.panel.set_image(None if qimage is None else QPixmap.fromImage(qimage))
            self._pending_image = None
        if quote is not None and self.panel.card is not None and quote[0] == self.panel.card.id:
            self.panel.set_collectr(quote[1])
        if priced is not None:
            self._apply_price(priced)
        if self.panel.search.text().strip():
            return
        if self.manual.active:
            if (
                match is not None
                and match.ocr_name
                and self.panel.card is not None
                and not _name_agrees(match.ocr_name, self.panel.card.name)
            ):
                self._unlock()
            else:
                if match is not None:
                    self.panel.update_live(match)
                return
        if match is not None and match.note and match.best is None:
            self.panel.show_reading(match.note)
            return
        if match is not None and match.note == "AI quota reached":
            self.panel.show_reading("AI quota reached")
            if match.best is not None:
                self.panel.update_live(match)
            return
        if match is None or match.best is None:
            if match is not None:
                self.panel.update_live(match)
            return
        incoming = self._catalog_card(match.best.card)
        replace_override = (
            self.user_override
            and event == "new_lock"
            and match.status == "matched"
            and self.panel.card is not None
            and incoming.name.casefold() != self.panel.card.name.casefold()
            and match.confidence >= 0.75
        )
        if replace_override:
            self.user_override = False
        name_replaces_stale = (
            bool(match.ocr_name)
            and _name_agrees(match.ocr_name, incoming.name)
            and self.panel.card is not None
            and not _name_agrees(match.ocr_name, self.panel.card.name)
        )
        if name_replaces_stale:
            self.user_override = False
        if self.user_override:
            self.panel.update_live(match)
            return
        locked = self.session.locked_id
        if locked is None or name_replaces_stale:
            show_new = self.panel.card is None or self.panel.card.id != incoming.id
        else:
            show_new = event == "new_lock"
        if show_new:
            printings = [self._catalog_card(item) for item in self.index.same_name(incoming.name)]
            self.panel.show_card(incoming, printings or [incoming], match)
            self._queue_image(incoming)
            self._queue_price(incoming)
            self._log_shown_price(incoming)
        else:
            if self.panel.card is not None and self.panel.card.id == incoming.id and incoming.prices and not self.panel.card.prices:
                self.panel.card.prices = incoming.prices
                self.panel.card.price_updated = incoming.price_updated
                self.panel.card.price_source = incoming.price_source
            self.panel.update_live(match)
        if time.time() - self._fx_at > 12 * 60 * 60:
            self._refresh_fx()

    def _manual_card(self, card: CatalogCard) -> None:
        self.manual.lock(card.id)
        self.user_override = True
        self.panel.set_manual_lock(True)
        self._queue_price(card)

    def _pick_rank(self, number: int) -> None:
        focus = QApplication.focusWidget()
        if isinstance(focus, QLineEdit):
            return
        self.panel.pick_ranked(number)

    def _catalog_card(self, card: CatalogCard) -> CatalogCard:
        """Show the catalog row, including prices the worker copy may have missed."""
        for stored in self.index.cards:
            if stored.id == card.id:
                if stored.prices and not card.prices:
                    card.prices = stored.prices
                    card.price_updated = stored.price_updated
                    card.price_source = stored.price_source
                    card.tcgplayer_url = stored.tcgplayer_url
                return stored if stored.prices else card
        return card

    def _log_shown_price(self, card: CatalogCard) -> None:
        from .pricing import pick_variant_price

        variant = self.panel.variant_id() or "unlimited"
        picked = pick_variant_price(card.prices, variant)
        if picked is None and variant != "unlimited":
            picked = pick_variant_price(card.prices, "unlimited")
        if picked is not None:
            log.info("price shown id=%s variant=%s market=%s", card.id, variant, picked["market"])
            return
        if self.panel.price_pending:
            reason = "pending"
        elif not card.prices:
            reason = "no-stored-price"
        else:
            reason = "no-variant"
        log.info("price missing id=%s reason=%s", card.id, reason)

    def _unlock(self) -> None:
        # A scan hotkey must not be followed by a stray unlock that wipes the price.
        if time.monotonic() - getattr(self, "_scan_hotkey_at", 0.0) < 1.0 and not self.manual.active:
            log.info("unlock ignored right after scan")
            return
        log.info("unlock: release pin and clear the result")
        self.manual.unlock()
        self.user_override = False
        self.session.reset()
        self.panel.go_live()
        self._notify("Live. Looking for a card.")

    def _open_collection(self) -> None:
        window = CollectionWindow(self._fx_rate, setting(self.config, "collection_api_origin"), self)
        window.exec()

    def _save_edition(self, edition: str) -> None:
        self.config["edition"] = edition or "unlimited"
        save_config({"edition": self.config["edition"]})

    def _apply_price(self, card: CatalogCard) -> None:
        for stored in self.index.cards:
            if stored.id == card.id:
                stored.prices = card.prices
                stored.price_updated = card.price_updated
                stored.price_source = card.price_source
                stored.tcgplayer_url = card.tcgplayer_url
                break
        if self.panel.card is not None and self.panel.card.id == card.id:
            self.panel.card.prices = card.prices
            self.panel.card.price_updated = card.price_updated
            self.panel.card.price_source = card.price_source
            self.panel.price_pending = False
            self.panel._render()
            self._log_shown_price(self.panel.card)

    def _queue_collectr(self, card: CatalogCard, grade: str) -> None:
        self._quote_token += 1
        token = self._quote_token
        env = self._env()

        def work() -> None:
            quote = quote_collectr(
                name=card.name,
                number=card.printed_number,
                set_name=card.set_name,
                grade=grade,
                env=env,
            )
            if token == self._quote_token:
                with self._state_lock:
                    self._pending_quote = (card.id, quote)

        QThreadPool.globalInstance().start(_NetJob(work))

    def _queue_price(self, card: CatalogCard) -> None:
        from .catalog import price_needs_fetch, store_card_price

        if not price_needs_fetch(card):
            return
        api_key = setting(self.config, "pokemon_tcg_api_key")
        self.panel.price_pending = True
        self.panel._render()

        def work() -> None:
            clone = replace(card, prices=dict(card.prices))
            started = time.perf_counter()
            try:
                refresh_card_price(clone, api_key)
                store_card_price(clone)
            except Exception:
                log.exception("price refresh")
            log.info("timing price_ms=%s id=%s", int((time.perf_counter() - started) * 1000), clone.id)
            with self._state_lock:
                self._pending_price = clone

        QThreadPool.globalInstance().start(_NetJob(work))

    def _queue_image(self, card: CatalogCard) -> None:
        url = card.image_large or card.image_small
        if not url:
            self.panel.set_image(None)
            return

        def work() -> None:
            try:
                blob = get_bytes(url, headers={"Accept": "image/*"}, timeout=20, attempts=2)
                image = decode_image(blob)
                qimage = None if image is None else bgr_to_qimage(image)
            except Exception:
                qimage = None
            self._pending_image = (card.id, qimage)

        QThreadPool.globalInstance().start(_NetJob(work))

    def _refresh_fx(self) -> None:
        self._fx_at = time.time()

        def work() -> None:
            rate, label = fetch_usd_cad(self._env())
            self._pending_fx = (rate, label)

        QThreadPool.globalInstance().start(_NetJob(work))

    def _add_to_collection(self) -> None:
        card = self.panel.card
        if card is None:
            self._notify("No card to add. The collection on this PC was not changed.")
            log.info("collection save skipped: no card")
            return
        variant = self.panel.variant_id()
        grade = self.panel.grade_text()
        _row_id, message = add_local_card(card, variant, grade)
        self._notify(message)
        log.info("collection local save: %s", message)
        origin = setting(self.config, "collection_api_origin")
        password = setting(self.config, "collection_password")
        if not origin.strip() and not password.strip():
            return

        def work() -> None:
            ok, remote = add_to_collection(origin, password, card, variant, grade)
            self._notify(remote)
            log.info("collection remote save ok=%s %s", ok, remote)

        QThreadPool.globalInstance().start(_NetJob(work))

    def _settings(self) -> None:
        dialog = SettingsDialog(self.config, self)
        if dialog.exec() != QDialog.Accepted:
            return
        save_config(dialog.values())
        self.config = load_config()
        from .gemini import ensure_gemini, reset_gemini_state

        reset_gemini_state()
        self.ai_label.setText(ensure_gemini())
        self._refresh_fx()
        if self.panel.card is not None:
            self._queue_collectr(self.panel.card, self.panel.grade_text())

    def _sync_recent(self) -> None:
        # A shorter first index: classic chase cards plus the sets people film most.
        # base1–base3 are Base, Jungle, and Fossil. base4 is Base Set 2.
        self._start_sync(
            ["base1", "base2", "base3", "base4", "sv1", "sv2", "sv3", "sv3pt5", "sv4", "sv5", "sv6", "sv7", "sv8"]
        )

    def _start_sync(self, set_ids: list[str] | None) -> None:
        if self._syncing:
            return
        self._syncing = True
        self.catalog_button.setEnabled(False)
        self.recent_button.setEnabled(False)
        api_key = setting(self.config, "pokemon_tcg_api_key")

        def progress(done: int, total: int, message: str) -> None:
            self._sync_message = message if not total else f"{message} ({done}/{total})"

        def work() -> None:
            def ready() -> None:
                try:
                    self._pending_index = load_index(str(catalog_path()))
                except Exception:
                    log.exception("reload catalog")

            try:
                result = sync_catalog(
                    str(catalog_path()),
                    set_ids=set_ids,
                    api_key=api_key,
                    progress=progress,
                    on_searchable=ready,
                )
                languages = [
                    part.strip()
                    for part in str(self.config.get("catalog_languages") or "en,ja,zh-tw,zh-cn").split(",")
                    if part.strip() and part.strip() != "en"
                ]
                extra = {}
                if set_ids is None and languages:
                    extra = sync_tcgdex_languages(str(catalog_path()), languages, progress=progress)
                ready()
                bits = [
                    f"Ready · {result['hashed']} new fingerprints, "
                    f"{result['skipped']} sets skipped, {result['errors']} set errors"
                ]
                for lang, info in extra.items():
                    bits.append(f"{lang} {info['sets']} sets / {info['cards']} cards")
                self._sync_message = " · ".join(bits)
            except Exception as error:
                log.exception("catalog sync")
                ready()
                self._sync_message = f"Catalog kept what it saved, then stopped: {error}"
                self.catalog_button.setEnabled(True)
                self.recent_button.setEnabled(True)
            finally:
                self._syncing = False

        QThreadPool.globalInstance().start(_NetJob(work))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._remember_layout()

    def moveEvent(self, event) -> None:
        super().moveEvent(event)
        self._remember_layout()

    def _restore_layout(self) -> None:
        saved = self.config.get("window")
        if isinstance(saved, dict) and saved.get("width") and saved.get("height"):
            rect = QRect(
                int(saved.get("x", 0)),
                int(saved.get("y", 0)),
                int(saved["width"]),
                int(saved["height"]),
            )
        else:
            rect = QRect(0, 0, 1280, 800)
        available = screen_available_for(rect)
        if not (isinstance(saved, dict) and saved.get("width")):
            rect.moveCenter(available.center())
        self.setGeometry(clamp_window_rect(rect, available, self.minimumSize()))
        sizes = self.config.get("splitter")
        if (
            isinstance(sizes, list)
            and len(sizes) == 2
            and all(isinstance(item, (int, float)) and int(item) >= 200 for item in sizes)
        ):
            self.splitter.setSizes([int(item) for item in sizes])
        else:
            width = max(self.width(), 1280)
            right = min(440, max(320, width // 3))
            self.splitter.setSizes([max(360, width - right), right])

    def _remember_layout(self) -> None:
        if not self._layout_ready:
            return
        geo = self.geometry()
        save_config(
            {
                "window": {"x": geo.x(), "y": geo.y(), "width": geo.width(), "height": geo.height()},
                "splitter": [int(item) for item in self.splitter.sizes()],
            }
        )

    def closeEvent(self, event) -> None:
        self._remember_layout()
        self.stop_event.set()
        self.running = False
        if self.worker_commands is not None:
            self.worker_commands.put(("quit",))
        if self.worker_process is not None:
            self.worker_process.join(timeout=1.5)
        if self.watch_thread is not None:
            self.watch_thread.join(timeout=1.5)
        super().closeEvent(event)


def configure_logging() -> None:
    log_path = data_dir() / "cardwatch.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.FileHandler(log_path, encoding="utf-8"), logging.StreamHandler()],
    )


class _NetJob(QRunnable):
    def __init__(self, fn) -> None:
        super().__init__()
        self._fn = fn

    def run(self) -> None:
        self._fn()


def start_ui_watchdog(log_path) -> None:
    """If the Qt event loop stalls for more than a second, dump every thread stack."""
    import faulthandler

    beat = {"at": time.monotonic()}

    def mark() -> None:
        beat["at"] = time.monotonic()

    timer = QTimer()
    timer.timeout.connect(mark)
    timer.start(200)
    # Keep the timer alive for the life of the process.
    start_ui_watchdog._timer = timer  # type: ignore[attr-defined]

    def watch() -> None:
        dumped = False
        while True:
            time.sleep(0.25)
            if time.monotonic() - beat["at"] > 1.0:
                if not dumped:
                    with open(log_path, "a", encoding="utf-8") as handle:
                        handle.write("\nUI thread stalled for more than 1 s\n")
                        faulthandler.dump_traceback(handle, all_threads=True)
                    dumped = True
            else:
                dumped = False

    threading.Thread(target=watch, name="cardwatch-ui-watchdog", daemon=True).start()


def run_app() -> None:
    configure_logging()
    app = QApplication.instance() or QApplication([])
    start_ui_watchdog(data_dir() / "cardwatch.log")
    window = MainWindow()
    window.show()
    app.exec()
