import unittest

from PIL import Image

from check_masks import compare


class MaskTests(unittest.TestCase):
    def test_coverage(self):
        for mode, ink, replacement, faint in (
            ("L", 255, 170, 1),
            ("RGBA", (255, 0, 0, 255), (0, 0, 255, 255), (0, 0, 0, 1)),
        ):
            with self.subTest(mode=mode):
                ref = Image.new(mode, (3, 3))
                ref.putpixel((1, 1), ink)
                edit = ref.copy()
                edit.putpixel((1, 1), replacement)
                self.assertEqual(compare(ref, edit)[0]["outside"], 0)
                edit.putpixel((0, 0), faint)
                counts, diff = compare(ref, edit)
                self.assertEqual(counts["outside"], 1)
                self.assertEqual(diff.getpixel((0, 0)), (255, 0, 0))
                self.assertEqual(compare(edit, ref)[0]["removed"], 1)

    def test_format(self):
        ref = Image.new("RGBA", (3, 3))
        for bad in (ref.convert("RGB"), ref.resize((4, 3))):
            with self.assertRaises(ValueError):
                compare(ref, bad)


if __name__ == "__main__":
    unittest.main()
