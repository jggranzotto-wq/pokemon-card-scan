"""Side panel: identity, confidence, and prices that follow the variant and grade."""

from __future__ import annotations

import threading

from PySide6.QtCore import QObject, QRunnable, Qt, QSize, QThreadPool, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QFrame,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .cards import CardIndex, CatalogCard
from .http_util import get_bytes
from .identify import Candidate, FrameMatch
from .pricing import (
    COLLECTR_NOT_CONNECTED,
    GRADES,
    VARIANTS,
    PriceView,
    Quote,
    build_price_view,
)
from .thumbs import recall, remember


def _placeholder_icon() -> QIcon:
    pixmap = QPixmap(46, 64)
    pixmap.fill(QColor("#2a2e3a"))
    return QIcon(pixmap)


class CardImage(QWidget):
    """The card art, scaled to this box with its aspect ratio kept.

    The name and set are separate labels. This widget never paints them on the art.
    """

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("cardImage")
        self._source = QPixmap()
        self._message = "No image yet"
        self._fitting = False
        self._max_height = 420
        self.setMinimumSize(140, 160)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_message(self, text: str) -> None:
        self._message = text
        self._source = QPixmap()
        self._fit_height()
        self.update()

    def set_source(self, pixmap: QPixmap | None) -> None:
        self._source = pixmap if pixmap is not None and not pixmap.isNull() else QPixmap()
        if self._source.isNull():
            self._message = "No image"
        self._fit_height()
        self.update()

    def set_max_art_height(self, height: int) -> None:
        self._max_height = max(160, min(420, int(height)))
        self._fit_height()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit_height()

    def _fit_height(self) -> None:
        if self._fitting:
            return
        width = max(140, self.width())
        if self._source.isNull():
            target = min(180, self._max_height)
        else:
            ratio = self._source.height() / max(1, self._source.width())
            target = int(max(160, min(self._max_height, width * ratio)))
        if abs(self.height() - target) <= 1:
            return
        self._fitting = True
        self.setFixedHeight(target)
        self._fitting = False

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.fillRect(self.rect(), QColor("#1b1e27"))
        if self._source.isNull():
            painter.setPen(QColor("#9aa0ad"))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self._message)
            return
        box = self.rect().adjusted(8, 8, -8, -8)
        scaled = self._source.scaled(box.size(), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        x = box.x() + max(0, (box.width() - scaled.width()) // 2)
        y = box.y() + max(0, (box.height() - scaled.height()) // 2)
        painter.drawPixmap(x, y, scaled)


def _market_label(card: CatalogCard) -> str:
    prices = card.prices or {}
    for key in ("unlimitedHolofoil", "unlimited", "holofoil", "normal", "reverseHolofoil"):
        row = prices.get(key) or {}
        market = row.get("market") if isinstance(row, dict) else None
        if isinstance(market, (int, float)) and market > 0:
            return f"${market:,.2f}"
    return ""


class _Job(QRunnable):
    def __init__(self, fn) -> None:
        super().__init__()
        self._fn = fn

    def run(self) -> None:
        self._fn()


def candidate_percent(distance: float) -> int:
    return max(0, min(100, int(round((1.0 - distance / 0.42) * 100))))


def _worth_showing(match: FrameMatch) -> bool:
    """Show the top card whenever the scan produced a candidate."""
    return match.best is not None


def confidence_word(confidence: float, status: str) -> str:
    if status == "no_card":
        return "No card"
    if status != "matched":
        return f"Best guess · {int(round(confidence * 100))}%"
    if confidence >= 0.82:
        word = "High"
    elif confidence >= 0.66:
        word = "Medium"
    else:
        word = "Low"
    return f"{word} · {int(round(confidence * 100))}%"


class PricePanel(QWidget):
    needs_collectr = Signal(object, str)
    manual_card = Signal(object)
    unlock_clicked = Signal()
    add_clicked = Signal()
    edition_changed = Signal(str)
    thumb_ready = Signal(str, object)
    search_ready = Signal(int, str, object)

    def __init__(self) -> None:
        super().__init__()
        self.card: CatalogCard | None = None
        self._index: CardIndex | None = None
        self._printings: dict[str, CatalogCard] = {}
        self._alt_cards: dict[str, CatalogCard] = {}
        self._collectr: Quote | None = None
        self._cad_rate: float | None = None
        self._cad_label = ""
        self._show_cad = True
        self._status = "no_card"
        self._confidence = 0.0
        self._signals = ""
        self._searching = False
        self._edition = "unlimited"
        self.manual_locked = False
        self.price_pending = False
        self._placeholder = _placeholder_icon()
        self._thumb_jobs: set[str] = set()
        self.thumb_ready.connect(self._apply_thumb)
        self._thumb_queue: list[str] = []
        self._thumb_timer = QTimer(self)
        self._thumb_timer.timeout.connect(self._pump_thumbs)

        self.lock_label = QLabel("Live")
        self.lock_label.setObjectName("lockState")
        self.banner = QLabel("Point a region at a card.")
        self.banner.setWordWrap(True)
        self.banner.setObjectName("banner")
        self.banner.setMaximumHeight(48)
        self.image = CardImage()
        self.name = QLabel("Waiting for a card")
        self.name.setWordWrap(True)
        self.name.setObjectName("cardName")
        self.meta = QLabel("")
        self.meta.setWordWrap(True)
        self.meta.setObjectName("cardMeta")

        self.printing = QComboBox()
        self.variant = QComboBox()
        for key, label in VARIANTS:
            self.variant.addItem(label, key)
        self.grade = QComboBox()
        self.grade.addItems(GRADES)
        self.printing.currentIndexChanged.connect(self._printing_changed)
        self.variant.currentIndexChanged.connect(self._variant_or_grade_changed)
        self.grade.currentIndexChanged.connect(self._variant_or_grade_changed)

        self.headline_title = QLabel("TCGPlayer market")
        self.headline_amount = QLabel("—")
        self.headline_amount.setObjectName("price")
        self.headline_detail = QLabel("")
        self.headline_detail.setWordWrap(True)
        self.headline_detail.setObjectName("priceDetail")
        self.cad = QLabel("")
        self.cad.setWordWrap(True)
        self.raw_title = QLabel("")
        self.raw_title.setWordWrap(True)
        self.raw_amount = QLabel("")
        self.collectr_amount = QLabel("Collectr · Not connected")
        self.collectr_amount.setObjectName("collectr")
        self.collectr_amount.setToolTip(COLLECTR_NOT_CONNECTED)

        self.cad_toggle = QCheckBox("Show CAD estimate")
        self.cad_toggle.setChecked(True)
        self.cad_toggle.toggled.connect(self._toggle_cad)

        self.search = QLineEdit()
        self.search.setPlaceholderText("Search name or number, Enter to lock")
        self.search.textChanged.connect(self._search_typed)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.timeout.connect(self._search_now)
        self._search_token = 0
        self.search_ready.connect(self._show_search_results)
        self.search.returnPressed.connect(self._lock_first_result)
        self.back_live = QPushButton("Back to live")
        self.back_live.setVisible(False)
        self.back_live.clicked.connect(self._back_to_live)
        self.alts = QListWidget()
        self.alts.setObjectName("candidates")
        self.alts.setIconSize(QSize(46, 64))
        self.alts.verticalScrollBar().valueChanged.connect(lambda _value: self._queue_visible_thumbs())
        self.alts.setSpacing(4)
        self.alts.setMinimumHeight(72 * 4 + 16)
        self.alts.setUniformItemSizes(True)
        self.alts.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.alts.itemClicked.connect(self._alt_clicked)
        self.alts.itemDoubleClicked.connect(self._alt_clicked)
        self.unlock_button = QPushButton("Unlock (F10)")
        self.unlock_button.setObjectName("unlockButton")
        self.unlock_button.setEnabled(False)
        self.unlock_button.clicked.connect(self.unlock_clicked.emit)
        self.add_button = QPushButton("Add to collection")
        self.add_button.setObjectName("addButton")
        self.add_button.clicked.connect(self.add_clicked.emit)

        form = QFormLayout()
        form.addRow("Set / printing", self.printing)
        form.addRow("Variant", self.variant)
        form.addRow("Grade", self.grade)

        details = QWidget()
        details.setObjectName("details")
        details_layout = QVBoxLayout(details)
        details_layout.setContentsMargins(0, 0, 0, 0)
        details_layout.setSpacing(6)
        for widget in (
            self.lock_label,
            self.banner,
            self.image,
            self.name,
            self.meta,
        ):
            details_layout.addWidget(widget)
        details_layout.addLayout(form)
        for widget in (
            self.headline_title,
            self.headline_amount,
            self.headline_detail,
            self.cad,
            self.raw_title,
            self.raw_amount,
            self.collectr_amount,
            self.cad_toggle,
        ):
            details_layout.addWidget(widget)
        details_layout.addStretch(1)

        self.scroll = QScrollArea()
        self.scroll.setObjectName("detailsScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setWidget(details)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)
        layout.addWidget(self.scroll, 1)
        layout.addWidget(self.unlock_button)
        layout.addWidget(self.add_button)

        self.candidate_panel = QWidget()
        self.candidate_panel.setObjectName("candidatePanel")
        candidates = QVBoxLayout(self.candidate_panel)
        candidates.setContentsMargins(0, 0, 0, 0)
        candidates.setSpacing(4)
        heading = QLabel("Candidates")
        heading.setObjectName("candidateHeading")
        candidates.addWidget(heading)
        candidates.addWidget(self.search)
        candidates.addWidget(self.back_live)
        candidates.addWidget(self.alts, 1)
        self.candidate_panel.setMinimumHeight(72 * 4 + 16 + 52)
        self._apply_style()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        # Keep the art short enough that the name and price are not pushed under the pinned buttons.
        room = self.scroll.viewport().height() - 300
        self.image.set_max_art_height(room)

    def bind_index(self, index: CardIndex | None) -> None:
        self._index = index

    def set_fx(self, rate: float | None, label: str) -> None:
        self._cad_rate = rate
        self._cad_label = label
        self._render()

    def set_collectr(self, quote: Quote) -> None:
        self._collectr = quote
        self._render()

    def set_image(self, pixmap: QPixmap | None) -> None:
        if pixmap is None or pixmap.isNull():
            self.image.set_message("No image")
            return
        self.image.set_source(pixmap)

    def show_card(self, card: CatalogCard, printings: list[CatalogCard], match: FrameMatch | None) -> None:
        self.card = card
        self.headline_amount.setVisible(True)
        if not self.manual_locked:
            self._set_lock("Auto")
        self._printings = {item.id: item for item in printings}
        if card.id not in self._printings:
            self._printings[card.id] = card
        self._collectr = None
        self.printing.blockSignals(True)
        self.printing.clear()
        for item in self._printings.values():
            self.printing.addItem(f"{item.set_name} · {item.printed_number}", item.id)
        index = self.printing.findData(card.id)
        if index >= 0:
            self.printing.setCurrentIndex(index)
        self.printing.blockSignals(False)
        self._select_variant(self._edition)
        if match is not None:
            self._confidence = match.confidence
            self._status = match.status
            self._signals = match.signals
            self._fill_alts(match.alternatives)
        self.image.set_message("Loading image…")
        self._request_thumb(card)
        self._render()
        self.needs_collectr.emit(card, self.grade.currentText())

    def set_manual_lock(self, locked: bool) -> None:
        self.manual_locked = locked
        self.unlock_button.setEnabled(locked)
        self.unlock_button.setText("Unlock pin (F10)" if locked else "Unlock (F10)")
        self._set_lock("Pinned by you" if locked else ("Auto" if self.card is not None else "Live"))
        self._render_banner()

    def go_live(self) -> None:
        """Drop the card, the price, and any auto lock. A typed search is cleared too."""
        self.manual_locked = False
        self.card = None
        self._searching = False
        self._signals = ""
        self._status = "no_card"
        self._confidence = 0.0
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        self.back_live.setVisible(False)
        self.alts.clear()
        self._alt_cards = {}
        self.unlock_button.setEnabled(False)
        self.unlock_button.setText("Unlock (F10)")
        self._set_lock("Live")
        self.name.setText("Looking for a card...")
        self.meta.setText("")
        self.headline_title.setText("")
        self.headline_amount.setText("")
        self.headline_amount.setVisible(False)
        self.headline_detail.setText("")
        self.cad.setText("")
        self.raw_title.setText("")
        self.raw_amount.setText("")
        self._set_banner(
            "Looking for a card...",
            "Nothing is priced until a card is in the region.",
            "#24262e",
            "#d5d8e0",
        )

    def show_reading(self, line: str) -> None:
        self.go_live()
        self.name.setText(line)
        self.headline_title.setText("Catalog")
        graded = any(token in line for token in ("CGC", "PSA", "BGS", "TAG", "ACE"))
        self.headline_amount.setText("No graded price available" if graded else "No price available")
        self.headline_amount.setVisible(True)
        self._set_banner(line, line, "#3a2a12", "#ffd59a")

    def update_live(self, match: FrameMatch) -> None:
        self._confidence = match.confidence
        self._status = match.status
        self._signals = match.signals
        if self._searching:
            self._set_lock("Search")
            return
        if self.manual_locked:
            self._fill_alts(match.alternatives)
            self._set_lock("Pinned by you")
            self._render_banner()
            return
        if match.best is None:
            self.card = None
            self._set_lock("Live")
            self.headline_amount.setVisible(False)
            self.headline_amount.setText("")
            self.headline_title.setText("")
            self.headline_detail.setText("")
            self._fill_alts(match.alternatives)
            self.name.setText("No card detected")
            self.meta.setText("")
            if match.note:
                self.show_reading(match.note)
                return
            self._set_banner(
                "No card detected",
                "No candidate stayed in the region.",
                "#24262e",
                "#d5d8e0",
            )
            return
        if self.card is None or self.card.id != match.best.card.id:
            printings = []
            if self._index is not None:
                printings = self._index.same_name(match.best.card.name)
            self.show_card(match.best.card, printings or [match.best.card], match)
            return
        if not self._searching:
            self._fill_alts(match.alternatives)
            self._set_lock("Auto")
        self._render()

    def variant_id(self) -> str:
        data = self.variant.currentData()
        return str(data or "unknown")

    def grade_text(self) -> str:
        return self.grade.currentText() or "Raw"

    def _select_variant(self, variant_id: str) -> None:
        self.variant.blockSignals(True)
        index = self.variant.findData(variant_id)
        self.variant.setCurrentIndex(index if index >= 0 else self.variant.findData("unknown"))
        self.variant.blockSignals(False)

    def _printing_changed(self) -> None:
        card_id = self.printing.currentData()
        card = self._printings.get(card_id)
        if card is None or (self.card and card.id == self.card.id):
            return
        self.card = card
        self._collectr = None
        self._select_variant(self._edition)
        self._render()
        self.manual_card.emit(card)
        self.needs_collectr.emit(card, self.grade.currentText())

    def set_edition(self, edition: str) -> None:
        keys = {key for key, _label in VARIANTS}
        self._edition = edition if edition in keys else "unlimited"
        self._select_variant(self._edition)

    def _variant_or_grade_changed(self) -> None:
        chosen = self.variant_id()
        if chosen and chosen != self._edition:
            self._edition = chosen
            self.edition_changed.emit(chosen)
        self._render()
        if self.card is not None:
            self.needs_collectr.emit(self.card, self.grade.currentText())

    def _toggle_cad(self, checked: bool) -> None:
        self._show_cad = checked
        self._render()

    def _set_lock(self, text: str) -> None:
        self.lock_label.setText(text)

    def _back_to_live(self) -> None:
        self._searching = False
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        self.back_live.setVisible(False)
        self._set_lock("Pinned by you" if self.manual_locked else "Live")
        self.alts.clear()
        self._alt_cards = {}

    def _search_typed(self, text: str) -> None:
        query = text.strip()
        self._searching = bool(query)
        self.back_live.setVisible(self._searching)
        if not self._searching:
            self._search_timer.stop()
            return
        self._set_lock("Search")
        self._search_timer.start(250)

    def _search_now(self) -> None:
        query = self.search.text().strip()
        if not query or self._index is None:
            return
        self._search_token += 1
        token = self._search_token
        index = self._index

        def work() -> None:
            hits = index.search_text(query, limit=60)
            self.search_ready.emit(token, query, hits)

        QThreadPool.globalInstance().start(_Job(work))

    def _show_search_results(self, token: int, query: str, hits: object) -> None:
        if token != self._search_token or self.search.text().strip() != query:
            return
        self.alts.clear()
        self._alt_cards = {}
        shown = list(hits or [])
        for card in shown:
            badge = {"en": "EN", "ja": "JP", "zh-tw": "CN", "zh-cn": "CN"}.get(getattr(card, "language", "en") or "en", "EN")
            year = f" · {card.set_year}" if card.set_year else ""
            price = _market_label(card)
            tail = f" · {price}" if price else ""
            self._add_row(card, f"{badge} {card.name} · {card.set_name} · {card.printed_number}{year}{tail}")
        if not shown:
            self.alts.addItem("No matches")
        self._queue_visible_thumbs()

    def _fill_alts(self, alternatives: list[Candidate]) -> None:
        if self._searching:
            return
        self.alts.clear()
        self._alt_cards = {}
        shown = []
        visible = list(alternatives[:8])
        for index, candidate in enumerate(visible, start=1):
            card = candidate.card
            shown.append(card)
            percent = candidate_percent(candidate.distance)
            prefix = f"{index}. " if index <= 9 else ""
            price = _market_label(card)
            tail = f"  {price}" if price else ""
            badge = {"en": "EN", "ja": "JP", "zh-tw": "CN", "zh-cn": "CN"}.get(getattr(card, "language", "en") or "en", "EN")
            source = f"{candidate.label} · " if getattr(candidate, "label", "") else ""
            self._add_row(card, f"{prefix}{source}{badge} {percent}%  {card.name} · {card.set_name} · {card.printed_number}{tail}")
        self._queue_visible_thumbs()

    def _add_row(self, card: CatalogCard, label: str) -> None:
        self._alt_cards[card.id] = card
        item = QListWidgetItem(self._placeholder, label)
        item.setData(Qt.UserRole, card.id)
        item.setSizeHint(QSize(0, 72))
        self.alts.addItem(item)

    def _queue_visible_thumbs(self) -> None:
        viewport = self.alts.viewport().rect()
        for row in range(self.alts.count()):
            item = self.alts.item(row)
            if item is None or not item.data(Qt.UserRole):
                continue
            if not self.alts.visualItemRect(item).intersects(viewport):
                continue
            card_id = str(item.data(Qt.UserRole))
            if card_id not in self._thumb_queue and card_id not in self._thumb_jobs:
                self._thumb_queue.append(card_id)
        if self._thumb_queue and not self._thumb_timer.isActive():
            self._thumb_timer.start(0)

    def _pump_thumbs(self) -> None:
        batch = self._thumb_queue[:3]
        self._thumb_queue = self._thumb_queue[3:]
        if not self._thumb_queue:
            self._thumb_timer.stop()
        for card_id in batch:
            card = self._alt_cards.get(card_id)
            if card is not None:
                self._request_thumb(card)

    def _request_thumb(self, card: CatalogCard) -> None:
        if card.id in self._thumb_jobs:
            return
        self._thumb_jobs.add(card.id)
        url = card.image_small or card.image_large

        def work() -> None:
            data = recall(card.id) or b""
            if not data and url:
                try:
                    data = get_bytes(url, headers={"Accept": "image/*"}, timeout=20, attempts=2)
                    remember(card.id, data)
                except Exception:
                    data = b""
            image = QImage.fromData(data) if data else QImage()
            self._thumb_jobs.discard(card.id)
            if not image.isNull():
                self.thumb_ready.emit(card.id, image)

        QThreadPool.globalInstance().start(_Job(work))

    def _apply_thumb(self, card_id: str, image: QImage) -> None:
        pixmap = QPixmap.fromImage(image)
        icon = QIcon(pixmap.scaled(46, 64, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        for row in range(self.alts.count()):
            item = self.alts.item(row)
            if item is not None and item.data(Qt.UserRole) == card_id:
                item.setIcon(icon)
        if self.card is not None and self.card.id == card_id:
            self.set_image(pixmap)

    def pick_ranked(self, number: int) -> None:
        if number < 1:
            return
        item = self.alts.item(number - 1)
        if item is not None:
            self._alt_clicked(item)

    def _lock_first_result(self) -> None:
        item = self.alts.item(0)
        if item is not None:
            self._alt_clicked(item)

    def _alt_clicked(self, item: QListWidgetItem) -> None:
        card = self._alt_cards.get(item.data(Qt.UserRole))
        if card is None:
            return
        printings = self._index.same_name(card.name) if self._index is not None else [card]
        self.show_card(card, printings, None)
        self.set_manual_lock(True)
        self.manual_card.emit(card)

    def _view(self) -> PriceView | None:
        if self.card is None:
            return None
        return build_price_view(
            prices=self.card.prices,
            variant=self.variant_id(),
            grade=self.grade_text(),
            price_source=self.card.price_source,
            price_updated=self.card.price_updated,
            collectr=self._collectr,
            cad_rate=self._cad_rate if self._show_cad else None,
            cad_label=self._cad_label,
        )

    def _signal_banner(self, text: str) -> str:
        if not self._signals:
            return text
        return f"{text} · {self._signals}"

    def _set_banner(self, text: str, tip: str, background: str, color: str) -> None:
        self.banner.setText(text)
        self.banner.setToolTip(tip)
        self.banner.setStyleSheet(
            f"background:{background};color:{color};padding:4px 8px;border-radius:6px;font-size:12px;"
        )

    def _render_banner(self) -> None:
        if self.card is None:
            self._set_banner(
                "Point a region at a card.",
                "Nothing is priced until a card is in frame.",
                "#24262e",
                "#d5d8e0",
            )
            return
        if self.manual_locked:
            self._set_banner(
                "📌  Locked (manual). Unlock with F10.",
                "Auto-detect will not replace this card. Unlock with the button or F10.",
                "#1c2740",
                "#d6e4ff",
            )
            return
        word = confidence_word(self._confidence, self._status)
        if self._status == "matched":
            self._set_banner(self._signal_banner(f"Matched · {word}"), word, "#143024", "#b8ffcf")
        else:
            self._set_banner(
                self._signal_banner(word if word.startswith("Best guess") else f"Best guess · {word}"),
                "Best guess. Other printings are in the list. Press 1-9 to pin one.",
                "#3a2a12",
                "#ffd59a",
            )

    def _render(self) -> None:
        self._render_banner()
        if self.card is None:
            if not self.name.text():
                self.name.setText("Looking for a card...")
            self.headline_amount.setVisible(False)
            return
        self.headline_amount.setVisible(True)
        card = self.card
        self.name.setText(card.name)
        year = f"{card.set_year} · " if card.set_year else ""
        rarity = f" · {card.rarity}" if card.rarity else ""
        self.meta.setText(f"{year}{card.set_name} · {card.printed_number}{rarity}")
        view = self._view()
        if view is None:
            return
        self.headline_title.setText(view.headline_title)
        if self.price_pending and not card.prices:
            self.headline_amount.setText("Looking up price…")
        elif (getattr(card, "language", "en") or "en") not in {"", "en"} and not card.prices:
            self.headline_amount.setText("No price available")
        elif not card.prices and (card.price_updated or "").strip():
            self.headline_amount.setText("No price available")
        else:
            self.headline_amount.setText(view.headline_amount)
        self.headline_detail.setText(view.headline_detail)
        self.headline_detail.setVisible(bool(view.headline_detail))
        cad_line = view.cad_line if self._show_cad else ""
        self.cad.setText(cad_line)
        self.cad.setVisible(bool(cad_line))
        self.raw_title.setText(view.raw_title)
        self.raw_title.setVisible(bool(view.raw_title))
        self.raw_amount.setText(view.raw_amount)
        self.raw_amount.setVisible(bool(view.raw_amount))
        if view.collectr_amount == "Not connected":
            self.collectr_amount.setText("Collectr · Not connected")
            self.collectr_amount.setToolTip(COLLECTR_NOT_CONNECTED)
        else:
            self.collectr_amount.setText(f"Collectr · {view.collectr_amount}")
            self.collectr_amount.setToolTip(view.collectr_detail or "")
        if self._status != "matched" and not self.manual_locked:
            self.headline_amount.setStyleSheet("color:#ffd59a;font-size:28px;font-weight:700;")
        elif view.headline_amount.startswith("$"):
            self.headline_amount.setStyleSheet("color:#8dffb0;font-size:28px;font-weight:700;")
        else:
            self.headline_amount.setStyleSheet("color:#ffd59a;font-size:22px;font-weight:700;")

    def _apply_style(self) -> None:
        self.setStyleSheet(
            """
            QWidget { background: #12141a; color: #e7e9ef; }
            QLabel { color: #e7e9ef; background: transparent; }
            QLabel#lockState { font-size: 13px; font-weight: 700; color: #9ec1ff; }
            QLabel#cardName { font-size: 18px; font-weight: 700; }
            QLabel#cardMeta, QLabel#priceDetail, QLabel#collectr { font-size: 12px; color: #b7bcc8; }
            QLabel#price { font-size: 26px; font-weight: 700; }
            QLabel#cardImage { background: #1b1e27; border-radius: 8px; }
            QComboBox, QLineEdit, QListWidget { background: #1b1e27; color: #e7e9ef; padding: 4px; }
            QPushButton { background: #2c6bed; color: white; padding: 8px; border-radius: 6px; }
            QScrollArea { border: none; background: #12141a; }
            """
        )
        self.candidate_panel.setStyleSheet(
            """
            QWidget#candidatePanel { background: #12141a; color: #e7e9ef; }
            QLabel { color: #e7e9ef; background: transparent; font-weight: 700; }
            QLineEdit, QListWidget { background: #1b1e27; color: #e7e9ef; padding: 4px; }
            """
        )
