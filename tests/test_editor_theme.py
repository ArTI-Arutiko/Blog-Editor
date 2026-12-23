"""Geometry checks for the control artwork without starting a desktop session."""
import unittest

from PIL import ImageColor

from editor_theme import BG, BORDER, CONTROL, PANEL, TEXT, readable, rounded_surface


class ContrastTests(unittest.TestCase):
    def test_readable_preserves_clear_pairs_and_corrects_collisions(self):
        self.assertEqual(readable(TEXT, PANEL), TEXT)
        self.assertEqual(readable('#004872', '#fafafa'), '#004872')
        self.assertEqual(readable('#777777', BG, 3), '#777777')
        self.assertNotEqual(readable(TEXT, '#dcdad5'), TEXT)
        self.assertNotEqual(readable(TEXT, '#bab5ab'), TEXT)

    def test_theme_colors_remain_legible_across_light_dark_and_midtone_backgrounds(self):
        def luminance(color):
            def linear(n):
                v = n / 255
                return v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4
            r, g, b = map(linear, ImageColor.getrgb(color))
            return .2126*r + .7152*g + .0722*b

        for surface in (BG, PANEL, '#dcdad5', '#ffffff', '#343434', '#336699',
                        '#747474', '#757575', '#767676', '#777777', '#cccccc'):
            for color in (surface, TEXT, '#45ce9e', BG, '#ffffff', '#888888'):
                ink = readable(color, surface)
                dark, light = sorted((luminance(ink), luminance(surface)))
                self.assertGreaterEqual((light+.05)/(dark+.05), 4.5, (surface, color, ink))


class RoundedSurfaceTests(unittest.TestCase):
    def test_corner_blends_with_parent_and_leaves_straight_edges_crisp(self):
        for scale in (1, 1.25, 2):
            with self.subTest(scale=scale):
                radius = round(6 * scale)
                image = rounded_surface((round(160 * scale), round(32 * scale)), radius,
                                        CONTROL, BORDER, PANEL)
                w, h = image.size
                for x in (0, w - 1):
                    for y in (0, h - 1):
                        self.assertEqual(image.getpixel((x, y)), ImageColor.getrgb(PANEL))
                self.assertEqual(image.getpixel((w // 2, 0)), ImageColor.getrgb(BORDER))
                self.assertEqual(image.getpixel((w // 2, 1)), ImageColor.getrgb(CONTROL))
                colors = image.crop((0, 0, radius, radius)).getcolors()
                self.assertGreater(len(colors), 3)  # intermediate shades on the curve

    def test_selected_card_has_two_pixel_outline(self):
        card = rounded_surface((160, 64), 8, CONTROL, '#58a6ff', stroke=2)
        self.assertEqual(card.getpixel((0, 0)), ImageColor.getrgb(BG))
        for x in (0, 1, 158, 159):
            self.assertEqual(card.getpixel((x, 32)), ImageColor.getrgb('#58a6ff'))
        self.assertEqual(card.getpixel((2, 32)), ImageColor.getrgb(CONTROL))
