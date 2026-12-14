"""Side panel: identity, confidence, and prices that follow the variant and grade."""

from __future__ import annotations

import threading

from PySide6.QtCore import Qt, QSize, Signal
from PySide6.QtGui import QColor, QIcon, QImage, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .cards import CardIndex, CatalogCard
from .http_util import get_bytes
from .identify import Candidate, FrameMatch
from .pricing import GRADES, VARIANTS, PriceView, Quote, build_price_view, default_variant
from .thumbs import recall, remember


def _placeholder_icon() -> QIcon:
    pixmap = QPixmap(46, 64)
    pixmap.fill(QColor("#2a2e3a"))
    return QIcon(pixmap)


def confidence_word(confidence: float, status: str) -> str:
    if status == "no_card":
        return "No card"
    if status != "matched":
        return f"Not confident · {int(round(confidence * 100))}%"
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
    thumb_ready = Signal(str, bytes)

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
        self._searching = False
        self.manual_locked = False
        self._placeholder = _placeholder_icon()
        self._thumb_jobs: set[str] = set()
        self.thumb_ready.connect(self._apply_thumb)

        self.banner = QLabel("Point a region at a card.")
        self.banner.setWordWrap(True)
        self.banner.setObjectName("banner")
        self.image = QLabel("No image yet")
        self.image.setAlignment(Qt.AlignCenter)
        self.image.setMinimumHeight(220)
        self.image.setObjectName("cardImage")
        self.name = QLabel("Waiting for a card")
        self.name.setWordWrap(True)
        self.name.setObjectName("cardName")
        self.meta = QLabel("")
        self.meta.setWordWrap(True)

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
        self.cad = QLabel("")
        self.cad.setWordWrap(True)
        self.raw_title = QLabel("")
        self.raw_title.setWordWrap(True)
        self.raw_amount = QLabel("")
        self.collectr_title = QLabel("Collectr")
        self.collectr_amount = QLabel("Not connected")
        self.collectr_amount.setObjectName("collectr")
        self.collectr_detail = QLabel("")
        self.collectr_detail.setWordWrap(True)

        self.cad_toggle = QCheckBox("Show CAD estimate")
        self.cad_toggle.setChecked(True)
        self.cad_toggle.toggled.connect(self._toggle_cad)

        self.search = QLineEdit()
        self.search.setPlaceholderText("Type a name or number, then click a result to lock it")
        self.search.textChanged.connect(self._search)
        self.search.returnPressed.connect(self._lock_first_result)
        self.alts = QListWidget()
        self.alts.setIconSize(QSize(46, 64))
        self.alts.setSpacing(4)
        self.alts.itemClicked.connect(self._alt_clicked)
        self.alts.itemDoubleClicked.connect(self._alt_clicked)
        self.unlock_button = QPushButton("Unlock (F10)")
        self.unlock_button.setEnabled(False)
        self.unlock_button.clicked.connect(self.unlock_clicked.emit)
        self.add_button = QPushButton("Add to collection")
        self.add_button.clicked.connect(self.add_clicked.emit)

        form = QFormLayout()
        form.addRow("Set / printing", self.printing)
        form.addRow("Variant", self.variant)
        form.addRow("Grade", self.grade)

        layout = QVBoxLayout(self)
        layout.addWidget(self.banner)
        layout.addWidget(self.image)
        layout.addWidget(self.name)
        layout.addWidget(self.meta)
        layout.addLayout(form)
        layout.addWidget(self.headline_title)
        layout.addWidget(self.headline_amount)
        layout.addWidget(self.headline_detail)
        layout.addWidget(self.cad)
        layout.addWidget(self.raw_title)
        layout.addWidget(self.raw_amount)
        layout.addWidget(self.collectr_title)
        layout.addWidget(self.collectr_amount)
        layout.addWidget(self.collectr_detail)
        layout.addWidget(self.cad_toggle)
        layout.addWidget(self.search)
        layout.addWidget(self.alts, 1)
        layout.addWidget(self.unlock_button)
        layout.addWidget(self.add_button)
        self._apply_style()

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
            self.image.setText("No image")
            self.image.setPixmap(QPixmap())
            return
        scaled = pixmap.scaled(260, 360, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self.image.setPixmap(scaled)
        self.image.setText("")

    def show_card(self, card: CatalogCard, printings: list[CatalogCard], match: FrameMatch | None) -> None:
        self.card = card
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
        self._select_variant(default_variant(card.rarity, card.prices))
        if match is not None:
            self._confidence = match.confidence
            self._status = match.status
            self._fill_alts(match.alternatives)
        self.image.setText("Loading image…")
        self.image.setPixmap(QPixmap())
        self._request_thumb(card)
        self._render()
        self.needs_collectr.emit(card, self.grade.currentText())

    def set_manual_lock(self, locked: bool) -> None:
        self.manual_locked = locked
        self.unlock_button.setEnabled(locked)
        self._render_banner()

    def update_live(self, match: FrameMatch) -> None:
        self._confidence = match.confidence
        self._status = match.status
        if self.manual_locked:
            if not self._searching:
                self._fill_alts(match.alternatives)
            self._render_banner()
            return
        if match.status == "no_card" and self.card is not None:
            if match.detection is not None:
                self.banner.setText("A card is in frame but not identified. The price above is the previous card, not this one.")
            else:
                self.banner.setText("Nothing readable in frame. The last card stays up so the price does not flicker off.")
            self.banner.setStyleSheet("background:#24262e;color:#d5d8e0;padding:8px;border-radius:6px;")
            return
        if not self._searching:
            self._fill_alts(match.alternatives)
        self._render_banner()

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
        self._select_variant(default_variant(card.rarity, card.prices))
        self._render()
        self.manual_card.emit(card)
        self.needs_collectr.emit(card, self.grade.currentText())

    def _variant_or_grade_changed(self) -> None:
        self._render()
        if self.card is not None:
            self.needs_collectr.emit(self.card, self.grade.currentText())

    def _toggle_cad(self, checked: bool) -> None:
        self._show_cad = checked
        self._render()

    def _search(self, text: str) -> None:
        query = text.strip()
        self._searching = len(query) >= 2
        if not self._searching or self._index is None:
            return
        self.alts.clear()
        self._alt_cards = {}
        shown = []
        for card in self._index.search_text(query):
            shown.append(card)
            self._add_row(card, f"{card.name} · {card.set_name} · {card.printed_number}")
        self._request_many(shown)

    def _fill_alts(self, alternatives: list[Candidate]) -> None:
        self.alts.clear()
        self._alt_cards = {}
        shown = []
        for candidate in alternatives:
            card = candidate.card
            shown.append(card)
            percent = max(0, min(100, int(round((1.0 - candidate.distance / 0.42) * 100))))
            self._add_row(card, f"{percent}%  {card.name} · {card.set_name} · {card.printed_number}")
        self._request_many(shown)

    def _add_row(self, card: CatalogCard, label: str) -> None:
        self._alt_cards[card.id] = card
        item = QListWidgetItem(self._placeholder, label)
        item.setData(Qt.UserRole, card.id)
        item.setSizeHint(QSize(0, 72))
        self.alts.addItem(item)

    def _request_many(self, cards: list[CatalogCard]) -> None:
        for card in cards:
            self._request_thumb(card)

    def _request_thumb(self, card: CatalogCard) -> None:
        cached = recall(card.id)
        if cached:
            self._apply_thumb(card.id, cached)
            return
        if card.id in self._thumb_jobs:
            return
        url = card.image_small or card.image_large
        if not url:
            return
        self._thumb_jobs.add(card.id)

        def work() -> None:
            try:
                data = get_bytes(url, headers={"Accept": "image/*"}, timeout=20, attempts=2)
                remember(card.id, data)
            except Exception:
                data = b""
            self._thumb_jobs.discard(card.id)
            if data:
                self.thumb_ready.emit(card.id, data)

        threading.Thread(target=work, daemon=True).start()

    def _apply_thumb(self, card_id: str, data: bytes) -> None:
        pixmap = QPixmap()
        if not pixmap.loadFromData(data):
            image = QImage.fromData(data)
            if image.isNull():
                return
            pixmap = QPixmap.fromImage(image)
        icon = QIcon(pixmap.scaled(46, 64, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        for row in range(self.alts.count()):
            item = self.alts.item(row)
            if item is not None and item.data(Qt.UserRole) == card_id:
                item.setIcon(icon)
        if self.card is not None and self.card.id == card_id:
            self.set_image(pixmap)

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

    def _render_banner(self) -> None:
        if self.card is None:
            self.banner.setText("Point a region at a card. Nothing is priced until a card is in frame.")
            return
        if self.manual_locked:
            self.banner.setText("📌  Locked (manual). Auto-detect will not replace this card. Unlock with F10.")
            self.banner.setStyleSheet("background:#1c2740;color:#d6e4ff;padding:8px;border-radius:6px;")
            return
        word = confidence_word(self._confidence, self._status)
        if self._status == "matched":
            self.banner.setText(f"Match · {word}")
            self.banner.setStyleSheet("background:#143024;color:#b8ffcf;padding:8px;border-radius:6px;")
        elif self._status == "uncertain":
            self.banner.setText(f"Check this card · {word}. Close printings are listed below.")
            self.banner.setStyleSheet("background:#3a2a12;color:#ffd59a;padding:8px;border-radius:6px;")
        else:
            self.banner.setText(word)
            self.banner.setStyleSheet("background:#24262e;color:#d5d8e0;padding:8px;border-radius:6px;")

    def _render(self) -> None:
        self._render_banner()
        if self.card is None:
            self.name.setText("Waiting for a card")
            self.meta.setText("")
            self.headline_amount.setText("—")
            return
        card = self.card
        self.name.setText(card.name)
        year = f"{card.set_year} · " if card.set_year else ""
        rarity = f" · {card.rarity}" if card.rarity else ""
        self.meta.setText(f"{year}{card.set_name} · {card.printed_number}{rarity}")
        view = self._view()
        if view is None:
            return
        self.headline_title.setText(view.headline_title)
        self.headline_amount.setText(view.headline_amount)
        self.headline_detail.setText(view.headline_detail)
        self.cad.setText(view.cad_line if self._show_cad else "")
        self.raw_title.setText(view.raw_title)
        self.raw_amount.setText(view.raw_amount)
        self.collectr_title.setText("Collectr")
        self.collectr_amount.setText(view.collectr_amount)
        self.collectr_detail.setText(view.collectr_detail)
        if view.headline_amount.startswith("$"):
            self.headline_amount.setStyleSheet("color:#8dffb0;font-size:28px;font-weight:700;")
        else:
            self.headline_amount.setStyleSheet("color:#ffd59a;font-size:22px;font-weight:700;")

    def _apply_style(self) -> None:
        self.setStyleSheet(
            """
            QWidget { background: #12141a; color: #e7e9ef; }
            QLabel { color: #e7e9ef; background: transparent; }
            QLabel#cardName { font-size: 20px; font-weight: 700; }
            QLabel#price { font-size: 28px; font-weight: 700; }
            QLabel#cardImage { background: #1b1e27; border-radius: 8px; color: #9aa0ad; }
            QComboBox, QLineEdit, QListWidget { background: #1b1e27; color: #e7e9ef; padding: 4px; }
            QPushButton { background: #2c6bed; color: white; padding: 8px; border-radius: 6px; }
            """
        )
