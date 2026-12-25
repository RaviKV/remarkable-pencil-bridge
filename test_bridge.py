"""Offline tests. Run: python -m unittest"""
import json, unittest
import bridge as b

STROKE = {"color": "blue", "width": 2, "points": [[0, 100, .5], [50, 150, .6]]}
DOT = {"color": "red", "width": 4, "points": [[9, 9, 1]]}


class Ink(unittest.TestCase):
    def test_adds_ink_twice_with_unique_ids(self):
        page = b.blank_page()
        for want in (2, 4):
            page = b.add_ink(page, b.clean_strokes([STROKE, DOT]))
            self.assertEqual(len(b.draw_info(page)[0]), want)
        ids = [x.item.item_id for x in b.read_blocks(b.io.BytesIO(page)) if isinstance(x, b.SceneLineItemBlock)]
        self.assertEqual(len(ids), len(set(ids)))

    def test_refuses_bad_strokes(self):
        nan = {**STROKE, "points": [[float("nan"), 1, 1]]}
        for bad in ([], [nan], [{**STROKE, "width": 99}], "x"):
            with self.assertRaises(b.Oops):
                b.clean_strokes(bad)

    def test_refuses_a_page_it_cannot_read(self):
        with self.assertRaises(Exception):
            b.add_ink(b.blank_page()[:-7], b.clean_strokes([STROKE]))


class Notebooks(unittest.TestCase):
    def files(self, kind="notebook"):
        c = {"fileType": kind, "cPages": {"pages": [{"id": "p1"}, {"id": "p2", "deleted": {"value": 1}}]}}
        return {"doc.content": json.dumps(c).encode(), "doc/p1.rm": b.blank_page()}

    def test_only_labelled_notebooks_are_editable(self):
        self.assertTrue(b.editable("Ideas" + b.SUFFIX))
        self.assertFalse(b.editable("Ideas"))

    def test_deleted_pages_are_hidden(self):
        self.assertEqual([p["id"] for p in b.open_doc(self.files())["pages"]], ["p1"])

    def test_copy_gets_a_new_id(self):
        self.assertFalse(any(n.startswith("doc") for n in b.copy_files(self.files())))

    def test_pdfs_are_refused(self):
        with self.assertRaises(b.Oops):
            b.open_doc(self.files("pdf"))


if __name__ == "__main__":
    unittest.main()
