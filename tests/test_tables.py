import unittest

import pandas as pd

from app.tables import make_table


class MakeTableTests(unittest.TestCase):
    def setUp(self):
        self.df = pd.DataFrame({"a": [1, 2], "b": [3, 4]})

    def test_read_only_by_default(self):
        t = make_table(self.df, name="X")
        self.assertIs(t.disabled, True)
        self.assertEqual(t.name, "X")
        self.assertFalse(t.show_index)
        self.assertEqual(t.pagination, "local")
        self.assertTrue(t.header_filters)
        self.assertEqual(t.layout, "fit_data_table")

    def test_editable_columns(self):
        t = make_table(self.df, name="X", editable={"b"})
        self.assertIs(t.disabled, False)
        self.assertIsNone(t.editors["a"])
        self.assertNotIn("b", t.editors)

    def test_titles_formatters_page_size(self):
        t = make_table(
            self.df,
            name="X",
            titles={"a": "A"},
            formatters={"b": {"type": "tickCross"}},
            page_size=5,
        )
        self.assertEqual(t.titles, {"a": "A"})
        self.assertEqual(t.formatters, {"b": {"type": "tickCross"}})
        self.assertEqual(t.page_size, 5)

    def test_editors_rederived_when_value_filled_later(self):
        t = make_table(pd.DataFrame(), name="X", editable={"b"})
        t.value = self.df
        self.assertIsNone(t.editors["a"])
        self.assertNotIn("b", t.editors)

    def test_unknown_editable_column_rejected(self):
        with self.assertRaises(ValueError):
            make_table(self.df, name="X", editable={"zz"})


if __name__ == "__main__":
    unittest.main()
