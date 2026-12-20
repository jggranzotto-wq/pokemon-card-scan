import unittest

from cardwatch.coords import (
    Monitor,
    exercise_coords,
    logical_point_to_physical,
    logical_rect_to_physical,
    region_on_a_monitor,
)


# Surface panel, 2304x1536 at 150%, left of a 1920x1080 primary at 100%.
# Qt logical origin of the left panel is -1536. Physical origin is -2304.
MIXED = [
    Monitor("DISPLAY1", (-1536, 0, 1536, 1024), (-2304, 0, 2304, 1536), 144, 1.5),
    Monitor("DISPLAY2", (0, 0, 1920, 1080), (0, 0, 1920, 1080), 96, 1.0),
]


class CoordTests(unittest.TestCase):
    def test_left_monitor_origin_is_negative_in_both_spaces(self):
        self.assertEqual(logical_point_to_physical(-1536, 0, MIXED), (-2304, 0))
        self.assertEqual(logical_point_to_physical(0, 0, MIXED), (0, 0))

    def test_point_on_the_150_percent_panel_scales_from_that_monitor(self):
        # 536 logical pixels in from the left edge, at 150%, is 804 physical pixels.
        self.assertEqual(logical_point_to_physical(-1000, 200, MIXED), (-2304 + 804, 300))

    def test_selection_on_the_surface_panel_becomes_physical_pixels(self):
        left, top, width, height = logical_rect_to_physical(-1400, 100, 200, 300, MIXED)
        self.assertEqual((left, top, width, height), (-2100, 150, 300, 450))
        self.assertTrue(region_on_a_monitor(left, top, width, height, MIXED))

    def test_primary_at_100_percent_keeps_the_saved_region(self):
        self.assertEqual(logical_rect_to_physical(1313, 434, 335, 361, MIXED), (1313, 434, 335, 361))
        self.assertTrue(region_on_a_monitor(1313, 434, 335, 361, MIXED))

    def test_region_past_the_monitor_is_rejected(self):
        self.assertFalse(region_on_a_monitor(1800, 900, 335, 361, MIXED))
        self.assertFalse(region_on_a_monitor(-2400, 0, 40, 40, MIXED))

    def test_selftest_mapping(self):
        exercise_coords()


if __name__ == "__main__":
    unittest.main()
