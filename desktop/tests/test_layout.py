import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("CARDWATCH_DATA_DIR", tempfile.mkdtemp(prefix="cardwatch-layout-"))

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication

from cardwatch.app import MainWindow, clamp_window_rect
from cardwatch.cards import CatalogCard
from cardwatch.config import load_config, save_config
from cardwatch.identify import Candidate, FrameMatch


def sample(card_id: str, name: str, number: str) -> CatalogCard:
    return CatalogCard(
        id=card_id,
        name=name,
        set_name="Prismatic Evolutions",
        set_id="sv8pt5",
        number=number,
        printed_total="131",
        rarity="Rare",
        set_year=2025,
        image_small="",
        image_large="",
        prices={"holofoil": {"market": 4.5}},
        price_updated="2026/10/15",
        price_source="pokemontcg.io",
    )


def global_rect(widget) -> QRect:
    return QRect(widget.mapToGlobal(widget.rect().topLeft()), widget.size())


def visible_global_rect(widget) -> QRect:
    visible = widget.visibleRegion().boundingRect()
    if visible.isEmpty():
        return QRect()
    return QRect(widget.mapToGlobal(visible.topLeft()), visible.size())


def ancestors(widget) -> set:
    found = set()
    parent = widget.parentWidget()
    while parent is not None:
        found.add(parent)
        parent = parent.parentWidget()
    return found


class LayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_clamp_keeps_a_1280x800_window_on_a_wide_desktop(self):
        available = QRect(0, 0, 6400, 1440)
        fitted = clamp_window_rect(QRect(200, 40, 1280, 800), available, QSize(800, 600))
        self.assertEqual(fitted.size(), QSize(1280, 800))
        self.assertTrue(available.contains(fitted))

    def test_clamp_shrinks_to_a_smaller_screen(self):
        available = QRect(0, 0, 1000, 700)
        fitted = clamp_window_rect(QRect(50, 50, 1280, 800), available, QSize(800, 600))
        self.assertEqual(fitted.size(), QSize(1000, 700))
        self.assertTrue(available.contains(fitted))

    def test_clamp_pulls_a_window_back_onto_the_desktop(self):
        available = QRect(0, 0, 6400, 1440)
        fitted = clamp_window_rect(QRect(7000, -40, 1280, 800), available, QSize(800, 600))
        self.assertTrue(available.contains(fitted))
        self.assertGreaterEqual(fitted.x(), 0)
        self.assertGreaterEqual(fitted.y(), 0)

    def test_window_geometry_round_trip(self):
        save_config({"window": {"x": 12, "y": 24, "width": 1280, "height": 800}, "splitter": [700, 400]})
        loaded = load_config()
        self.assertEqual(loaded["window"]["width"], 1280)
        self.assertEqual(loaded["splitter"], [700, 400])

    def test_panels_do_not_overlap_or_clip_at_several_sizes(self):
        window = MainWindow()
        window.show()
        cards = [
            sample("sv8pt5-40", "Sylveon", "40"),
            sample("sv8pt5-41", "Sylveon ex", "41"),
            sample("swsh10pt5-35", "Sylveon", "35"),
            sample("xy3-72", "Sylveon", "72"),
            sample("ex10-100", "Warp Energy", "100"),
        ]
        match = FrameMatch(
            "uncertain",
            0.46,
            Candidate(cards[0], 0.22),
            [Candidate(card, 0.2 + index * 0.05) for index, card in enumerate(cards)],
        )
        window.panel.show_card(cards[0], cards[:2], match)
        window.panel.set_manual_lock(True)
        pixmap_source = __import__("PySide6.QtGui", fromlist=["QPixmap"]).QPixmap(120, 168)
        pixmap_source.fill(QColor("#c080d0"))
        window.panel.set_image(pixmap_source)
        self.app.processEvents()

        shots = Path(os.environ.get("CARDWATCH_LAYOUT_SHOTS", ""))
        if shots:
            shots.mkdir(parents=True, exist_ok=True)

        for width, height in ((820, 630), (1024, 700), (1280, 800), (1920, 1080)):
            window.resize(width, height)
            window.splitter.setSizes([max(360, width - 420), min(420, width // 3)])
            self.app.processEvents()
            self.assertGreaterEqual(window.width(), 800)
            self.assertGreaterEqual(window.height(), 600)
            self._assert_clean(window, f"{width}x{height}")
            if shots:
                window.grab().save(str(shots / f"cardwatch-{width}x{height}.png"))

        window.close()

    def _assert_clean(self, window, label: str) -> None:
        panel = window.panel
        widgets = [
            panel.banner,
            panel.image,
            panel.name,
            panel.meta,
            panel.printing,
            panel.variant,
            panel.grade,
            panel.headline_title,
            panel.headline_amount,
            panel.headline_detail,
            panel.collectr_amount,
            panel.cad_toggle,
            panel.search,
            panel.alts,
            panel.unlock_button,
            panel.add_button,
            window.preview,
        ]
        widgets = [widget for widget in widgets if widget.isVisible()]
        for index, left in enumerate(widgets):
            for right in widgets[index + 1 :]:
                if left in ancestors(right) or right in ancestors(left):
                    continue
                intersection = visible_global_rect(left).intersected(visible_global_rect(right))
                self.assertFalse(
                    intersection.width() > 1 and intersection.height() > 1,
                    f"{label}: {left.objectName() or left.__class__.__name__} overlaps "
                    f"{right.objectName() or right.__class__.__name__} by {intersection.width()}x{intersection.height()}",
                )
            self._assert_not_clipped(left, label)

        name_box = global_rect(panel.name)
        image_box = global_rect(panel.image)
        self.assertGreaterEqual(name_box.top(), image_box.bottom() - 1, f"{label}: name covers the card image")
        self.assertGreaterEqual(panel.alts.height(), 72 * 4, f"{label}: candidate list is shorter than 4 rows")
        for button in (panel.unlock_button, panel.add_button):
            self.assertFalse(panel.scroll.isAncestorOf(button), f"{label}: {button.text()} scrolled away")
            shown = visible_global_rect(button)
            self.assertEqual(shown.size(), button.size(), f"{label}: {button.text()} is clipped")
            self.assertTrue(global_rect(window).contains(shown), f"{label}: {button.text()} is off the window")
        self.assertNotIn("Add a key from the Collectr", panel.collectr_amount.text())
        self.assertIn("Not connected", panel.collectr_amount.text())
        self.assertIn("Collectr API", panel.collectr_amount.toolTip())

    def _assert_not_clipped(self, widget, label: str) -> None:
        parent = widget.parentWidget()
        while parent is not None:
            if parent.objectName() == "qt_scrollarea_viewport" or parent.__class__.__name__ == "QScrollArea":
                return
            bounds = parent.rect().adjusted(-2, -2, 2, 2)
            local = QRect(widget.mapTo(parent, widget.rect().topLeft()), widget.size())
            self.assertTrue(
                bounds.contains(local),
                f"{label}: {widget.objectName() or widget.__class__.__name__} is clipped by "
                f"{parent.objectName() or parent.__class__.__name__}",
            )
            parent = parent.parentWidget()


if __name__ == "__main__":
    unittest.main()
