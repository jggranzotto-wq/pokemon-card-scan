"""Window for the collection stored on this PC."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from .collection_store import export_csv, list_cards, remove_card, set_quantity, totals
from .http_util import get_json


class CollectionWindow(QDialog):
    def __init__(self, cad_rate: float | None, origin: str, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Collection on this PC")
        self.resize(860, 520)
        self._cad_rate = cad_rate
        self._origin = origin
        self.filter = QLineEdit()
        self.filter.setPlaceholderText("Filter by name, set, or number")
        self.filter.textChanged.connect(self.refresh)
        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels(["Name", "Set", "Number", "Lang", "Variant", "Grade", "Qty", "Price"])
        self.total = QLabel("")
        self.tracker = QLabel("Checking the optional tracker…")
        remove = QPushButton("Remove selected")
        remove.clicked.connect(self._remove)
        plus = QPushButton("Quantity +")
        plus.clicked.connect(lambda: self._bump(1))
        minus = QPushButton("Quantity −")
        minus.clicked.connect(lambda: self._bump(-1))
        export = QPushButton("Export CSV")
        export.clicked.connect(self._export)
        row = QHBoxLayout()
        for button in (plus, minus, remove, export):
            row.addWidget(button)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("This list is saved in CardWatch on this PC. It does not depend on the web tracker."))
        layout.addWidget(self.filter)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.total)
        layout.addWidget(self.tracker)
        layout.addLayout(row)
        self.refresh()
        QTimer.singleShot(0, self._probe)

    def refresh(self) -> None:
        rows = list_cards(self.filter.text())
        self.table.setRowCount(len(rows))
        for index, item in enumerate(rows):
            values = [
                item["name"],
                item["set_name"] or "",
                item["number"] or "",
                item["language"] or "",
                item["variant"] or "",
                item["grade"] or "",
                str(item["quantity"]),
                item["price_text"] or "No price available",
            ]
            for column, value in enumerate(values):
                cell = QTableWidgetItem(value)
                if column == 0:
                    cell.setData(Qt.UserRole, int(item["id"]))
                self.table.setItem(index, column, cell)
        usd, cad = totals(rows, self._cad_rate)
        cad_text = f" · ≈ ${cad:,.2f} CAD" if cad is not None else ""
        self.total.setText(f"{len(rows)} rows · ${usd:,.2f} USD{cad_text}")

    def _selected_id(self) -> int | None:
        row = self.table.currentRow()
        if row < 0:
            return None
        cell = self.table.item(row, 0)
        if cell is None:
            return None
        return int(cell.data(Qt.UserRole))

    def _bump(self, delta: int) -> None:
        row_id = self._selected_id()
        row = self.table.currentRow()
        if row_id is None or row < 0:
            return
        current = int(self.table.item(row, 6).text())
        set_quantity(row_id, current + delta)
        self.refresh()

    def _remove(self) -> None:
        row_id = self._selected_id()
        if row_id is None:
            return
        remove_card(row_id)
        self.refresh()

    def _export(self) -> None:
        path, _filter = QFileDialog.getSaveFileName(self, "Export collection", "collection.csv", "CSV (*.csv)")
        if path:
            export_csv(path, list_cards(self.filter.text()))

    def _probe(self) -> None:
        origin = (self._origin or "").strip().rstrip("/")
        if not origin:
            self.tracker.setText("Optional tracker is not configured. This window is the collection.")
            return
        try:
            get_json(origin, attempts=1, timeout=8)
            self.tracker.setText(f"Optional tracker responded: {origin}")
        except Exception as exc:
            self.tracker.setText(f"Optional tracker is not reachable ({origin}): {exc}")
