import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend/dazedtl/engine"))

import cv2
import numpy as np
from util.screen_scan import scan


def picture(folder, draw):
    """A 816x624 screen of dark map with a framed status page from x 100 to
    400, drawn further by *draw*, saved as a PNG."""
    image = np.full((624, 816, 3), 40, np.uint8)
    cv2.rectangle(image, (100, 100), (400, 500), (210, 200, 160), 3)
    draw(image)
    path = Path(folder) / f"{len(list(Path(folder).iterdir()))}.png"
    cv2.imwrite(str(path), image)
    return path


def text(image, words, x, y):
    cv2.putText(
        image, words, (x, y + 20), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2
    )


class ScreenScanTests(unittest.TestCase):
    def test_sprite_text_past_its_frame_is_found_and_text_that_fits_is_not(self):
        # A status page drawn as sprites over a picture frame, whose English
        # lines ran out of the frame onto the map in a player's screenshot.
        with TemporaryDirectory() as folder:
            line = {"text": "far out of anyone's reach", "sprite": "Sprite"}

            def facts(draw, rect, **extra):
                shown = picture(folder, draw)
                found = scan(shown, {"texts": [{**line, "rect": rect, **extra}]})
                return [fact["fact"] for fact in found]

            self.assertEqual(
                facts(
                    lambda image: text(image, "far out of anyone's reach", 300, 300),
                    [300, 300, 200, 28],
                ),
                ["crosses-border"],
            )
            # Inside the frame; a price set against its right edge.
            self.assertEqual(
                facts(
                    lambda image: text(image, "Serious", 150, 300), [150, 300, 100, 28]
                ),
                [],
            )
            self.assertEqual(
                facts(lambda image: text(image, "150 G", 330, 300), [330, 300, 68, 28]),
                [],
            )

            # A fence behind a label: many straight edges are a texture.
            def fence(image):
                for column in range(420, 700, 12):
                    cv2.line(image, (column, 200), (column, 450), (230, 230, 230), 2)
                text(image, "Village gate", 450, 300)

            self.assertEqual(facts(fence, [450, 300, 160, 28]), [])
            # Past the screen, past its own sprite's frame, and across a
            # window's edge it is drawn over.
            self.assertEqual(
                facts(lambda image: None, [700, 50, 160, 28]), ["past-screen"]
            )
            self.assertEqual(
                facts(lambda image: None, [150, 50, 160, 28], frame=[150, 50, 100, 40]),
                ["past-frame"],
            )
            # A sprite with a NaN transform sends null or NaN: that row is skipped.
            self.assertEqual(facts(lambda image: None, [24, 544, None, 40]), [])
            self.assertEqual(facts(lambda image: None, [24, float("nan"), 50, 40]), [])
            shown = picture(folder, lambda image: None)
            found = scan(
                shown,
                {
                    "windows": [
                        {
                            "window": "Window_Status",
                            "frame": [0, 0, 408, 300],
                            "padding": 18,
                        }
                    ],
                    "texts": [{**line, "rect": [350, 100, 150, 28]}],
                },
            )
            self.assertEqual(
                [(fact["fact"], fact["note"]) for fact in found],
                [
                    (
                        "crosses-border",
                        "This text runs across the edge of Window_Status.",
                    )
                ],
            )


if __name__ == "__main__":
    unittest.main()
