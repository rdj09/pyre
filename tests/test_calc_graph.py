"""app.calc.graph: content keys, memo hits, affected sets, value-keyed cutoff, LRU, disk."""

import tempfile
import unittest
from pathlib import Path

from app.calc.cache import DiskCache, GroundUpCodec, JsonCodec
from app.calc.graph import Graph, GraphError, Memo, content_key
from pyre._core import GroundUpLosses


def _diamond(memo=None, disk=None) -> Graph:
    g = Graph(memo=memo, disk=disk)
    g.input("a", 1)
    g.input("b", 10)
    g.node("double", lambda a: 2 * a, ["a"])
    g.node("plus_b", lambda d, b: d + b, ["double", "b"])
    g.node("only_b", lambda b: -b, ["b"])
    return g


class TestKeys(unittest.TestCase):
    def test_content_key_is_canonical(self):
        self.assertEqual(content_key({"x": 1, "y": [1, 2]}), content_key({"y": [1, 2], "x": 1}))
        self.assertNotEqual(content_key({"x": 1}), content_key({"x": 2}))
        self.assertEqual(content_key(float("nan")), content_key(float("nan")))

    def test_input_key_changes_only_with_content(self):
        g = _diamond()
        k = g.key("a")
        self.assertEqual(g.set_input("a", 1), set())
        self.assertEqual(g.key("a"), k)
        g.set_input("a", 2)
        self.assertNotEqual(g.key("a"), k)

    def test_explicit_identity_key(self):
        g = Graph()
        g.input("data", object(), key="v1")
        g.node("n", lambda d: 1, ["data"])
        k = g.key("n")
        self.assertEqual(g.set_input("data", object(), key="v1"), set())
        self.assertEqual(g.key("n"), k)
        self.assertEqual(g.set_input("data", object(), key="v2"), {"n"})

    def test_downstream_keys_change_only_where_they_depend(self):
        g = _diamond()
        before = {n: g.key(n) for n in ("double", "plus_b", "only_b")}
        affected = g.set_input("a", 5)
        self.assertEqual(affected, {"double", "plus_b"})
        self.assertEqual(g.key("only_b"), before["only_b"])
        self.assertNotEqual(g.key("double"), before["double"])


class TestMemo(unittest.TestCase):
    def test_get_computes_once_and_logs(self):
        g = _diamond()
        self.assertEqual(g.get("plus_b"), 12)
        self.assertEqual(g.recompute_log, ["double", "plus_b"])
        g.get("plus_b")
        self.assertEqual(g.recompute_log, ["double", "plus_b"])

    def test_unchanged_branch_hits_the_memo(self):
        g = _diamond()
        g.get("plus_b"), g.get("only_b")
        g.recompute_log.clear()
        g.set_input("a", 3)
        self.assertEqual(g.get("plus_b"), 16)
        self.assertEqual(g.get("only_b"), -10)
        self.assertEqual(g.recompute_log, ["double", "plus_b"])

    def test_going_back_finds_the_old_values(self):
        g = _diamond()
        g.get("plus_b")
        g.set_input("a", 3)
        g.get("plus_b")
        g.recompute_log.clear()
        g.set_input("a", 1)  # "undo"
        self.assertEqual(g.get("plus_b"), 12)
        self.assertEqual(g.recompute_log, [])

    def test_is_fresh_and_peek(self):
        g = _diamond()
        self.assertFalse(g.is_fresh("double"))
        self.assertIsNone(g.peek("double"))
        g.get("double")
        self.assertTrue(g.is_fresh("double"))
        self.assertEqual(g.peek("double"), 2)
        g.set_input("a", 4)
        self.assertFalse(g.is_fresh("double"))

    def test_failures_are_memoised_and_re_raised(self):
        g = Graph()
        g.input("x", 0)
        calls = []

        def inv(x):
            calls.append(x)
            return 1 / x

        g.node("inv", inv, ["x"])
        g.node("twice", lambda v: 2 * v, ["inv"])
        for _ in range(2):
            with self.assertRaises(ZeroDivisionError):
                g.get("twice")
        self.assertEqual(calls, [0])
        self.assertIsInstance(g.error("inv"), ZeroDivisionError)
        g.set_input("x", 2)
        self.assertEqual(g.get("twice"), 1.0)

    def test_shared_memo_computes_identical_nodes_once(self):
        memo = Memo()
        g1, g2 = _diamond(memo), _diamond(memo)
        g1.get("plus_b")
        self.assertEqual(g2.get("plus_b"), 12)
        self.assertEqual(g2.recompute_log, [])
        g2.set_input("a", 7)
        g2.get("plus_b")
        self.assertEqual(g2.recompute_log, ["double", "plus_b"])

    def test_lru_bounds(self):
        memo = Memo(max_entries=2)
        memo.put("a", 1), memo.put("b", 2)
        memo.get("a")
        memo.put("c", 3)
        self.assertEqual(sorted(memo._data), ["a", "c"])
        heavy = Memo(max_entries=10, max_weight=100)
        heavy.put("x", 1, weight=60), heavy.put("y", 2, weight=60)
        self.assertNotIn("x", heavy)
        self.assertEqual(heavy.weight, 60)

    def test_provide_stores_a_result_for_the_current_key(self):
        g = _diamond()
        key = g.structural_key("plus_b")
        self.assertTrue(g.provide("plus_b", 99))
        self.assertEqual(g.get("plus_b"), 99)
        g.set_input("a", 2)
        self.assertFalse(g.provide("plus_b", 5, key=key))  # a superseded key
        self.assertEqual(g.get("plus_b"), 14)

    def test_missing_lists_unmemoised_expensive_nodes(self):
        g = Graph()
        g.input("n", 3)
        g.node("cheap", lambda n: n + 1, ["n"])
        g.node("sim", lambda c: [c] * 3, ["cheap"], expensive=True)
        g.node("stat", lambda s: sum(s), ["sim"])
        self.assertEqual(g.missing("stat"), {"sim"})
        g.provide("sim", [1, 2, 3])
        self.assertEqual(g.missing("stat"), set())
        self.assertEqual(g.get("stat"), 6)
        self.assertNotIn("sim", g.recompute_log)


class TestValueKeyed(unittest.TestCase):
    def test_selector_stops_unrelated_changes(self):
        g = Graph()
        g.input("settings", {"trend": 0.05, "method": "CL"})
        g.node("trend", lambda s: s["trend"], ["settings"], key_by_value=True)
        g.node("trended", lambda t: 100 * (1 + t), ["trend"])
        g.get("trended")
        g.recompute_log.clear()
        affected = g.set_input("settings", {"trend": 0.05, "method": "BF"})
        self.assertEqual(affected, {"trend"})  # re-evaluated, same value: cut off
        g.get("trended")
        self.assertEqual(g.recompute_log, ["trend"])
        affected = g.set_input("settings", {"trend": 0.1, "method": "BF"})
        self.assertEqual(affected, {"trend", "trended"})

    def test_value_keyed_node_cannot_depend_on_expensive(self):
        g = Graph()
        g.input("x", 1)
        g.node("sim", lambda x: x, ["x"], expensive=True)
        with self.assertRaises(GraphError):
            g.node("sel", lambda s: s, ["sim"], key_by_value=True)


class TestStructure(unittest.TestCase):
    def test_unknown_dep_and_remove_guards(self):
        g = _diamond()
        with self.assertRaises(GraphError):
            g.node("bad", lambda z: z, ["zzz"])
        with self.assertRaises(GraphError):
            g.remove("double")  # plus_b needs it
        g.remove("plus_b")
        g.remove("double")
        self.assertNotIn("double", g)

    def test_replacing_a_node_changes_downstream_keys(self):
        g = _diamond()
        k = g.key("plus_b")
        g.node("double", lambda a: 3 * a, ["a"], version="2")
        self.assertNotEqual(g.key("plus_b"), k)
        self.assertEqual(g.get("plus_b"), 13)

    def test_unset_input(self):
        g = Graph()
        g.input("x")
        g.node("y", lambda x: x, ["x"])
        with self.assertRaises(GraphError):
            g.get("y")
        self.assertFalse(g.is_fresh("y"))
        self.assertEqual(g.set_input("x", 1), {"y"})


class TestDiskCache(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "cache" / "calc"

    def _graph(self, disk):
        g = Graph(disk=disk)
        g.input("x", 3)
        g.node("fit", lambda x: {"mu": x / 2}, ["x"], persist=True, codec=JsonCodec())
        return g

    def test_persisted_node_is_read_back_by_a_new_graph(self):
        disk = DiskCache(self.root)
        self._graph(disk).get("fit")
        self.assertEqual(len(disk.files()), 1)
        g = self._graph(DiskCache(self.root))
        self.assertEqual(g.get("fit"), {"mu": 1.5})
        self.assertEqual(g.recompute_log, [])
        self.assertEqual(g.disk_log, ["fit"])
        self.assertTrue((self.root / "README.txt").exists())

    def test_deleting_or_corrupting_the_cache_is_safe(self):
        disk = DiskCache(self.root)
        self._graph(disk).get("fit")
        disk.files()[0].write_text("{not json", encoding="utf-8")
        g = self._graph(DiskCache(self.root))
        self.assertEqual(g.get("fit"), {"mu": 1.5})
        self.assertEqual(g.recompute_log, ["fit"])
        import shutil

        shutil.rmtree(self.root)
        self.assertEqual(self._graph(DiskCache(self.root)).get("fit"), {"mu": 1.5})

    def test_ground_up_round_trip(self):
        codec = GroundUpCodec()
        gu = GroundUpLosses([0, 2, 2, 5], [1.0, 2.5, 3.0, 4.0, 5.5])
        path = self.root / f"x{codec.suffix}"
        path.parent.mkdir(parents=True)
        codec.dump(gu, path)
        self.assertEqual(codec.load(path), gu)
        empty = GroundUpLosses([0, 0, 0], [])
        codec.dump(empty, path)
        self.assertEqual(codec.load(path), empty)


if __name__ == "__main__":
    unittest.main()
