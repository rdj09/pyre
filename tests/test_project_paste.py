"""A paste: several cell edits committed as one change, undone and redone as one step."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.project import events as ev
from app.project.events import Event, ReplayError
from app.project.session import EditRejected, ProjectSession
from app.service import parse_claims_csv, parse_exposures_csv

DEMO = Path(__file__).resolve().parent.parent / "examples" / "panel_demo"


class PasteTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.session = ProjectSession.create(self.tmp / "P.freyja", "P")
        self.addCleanup(self.session.close)
        self.session.load_many([
            ("claims", parse_claims_csv(DEMO / "claims_demo.csv"), "demo"),
            ("exposures", parse_exposures_csv(DEMO / "exposures_demo.csv"), "demo"),
        ])

    def row(self, key: str) -> int:
        return self.session.row_of("claims", key)

    def value(self, key: str, field: str):
        return ev.current_value(self.session.state, "claims", key, field)

    def paste(self):
        return self.session.set_cells("claims", [
            (self.row("CLM001|12"), "cumulative_paid", 55_000),
            (self.row("CLM001|24"), "cumulative_paid", 95_000),
            (self.row("CLM002|12"), "status", "Closed"),
        ])


class TestPaste(PasteTestCase):
    def test_one_change_of_several_cells(self):
        events = self.paste()
        self.assertEqual(len(events), 3)
        leader = events[0].seq
        self.assertIsNone(events[0].target_seq)
        self.assertEqual([e.target_seq for e in events[1:]], [leader, leader])
        self.assertEqual(self.session.state.undo_stack[-1], leader)
        self.assertEqual(len(self.session.state.active), 3)
        self.assertEqual(self.value("CLM001|24", "cumulative_paid"), 95_000.0)
        self.assertEqual(self.session.group_size(leader), 3)

    def test_one_undo_undoes_the_whole_paste_and_redo_restores_it(self):
        events = self.paste()
        self.session.undo()
        self.assertEqual(self.session.state.active, [])
        self.assertEqual(self.value("CLM001|24", "cumulative_paid"), 90_000.0)
        self.assertEqual(self.value("CLM002|12", "status"), "Open")
        statuses = {e.seq: self.session.state.status[e.seq] for e in events}
        self.assertEqual(set(statuses.values()), {ev.UNDONE})
        self.session.redo()
        self.assertEqual(len(self.session.state.active), 3)
        self.assertEqual(self.value("CLM002|12", "status"), "Closed")

    def test_reopening_replays_the_same_state(self):
        self.paste()
        self.session.undo()
        self.session.redo()
        path = self.session.path
        self.session.close()
        again = ProjectSession.open(path)
        self.addCleanup(again.close)
        self.assertEqual(len(again.state.active), 3)
        self.assertEqual(ev.current_value(again.state, "claims", "CLM001|12", "cumulative_paid"),
                         55_000.0)

    def test_a_pasted_cell_can_be_reverted_on_its_own(self):
        self.paste()
        self.session.revert_cell("claims", "CLM001|24", "cumulative_paid")
        self.assertEqual(self.value("CLM001|24", "cumulative_paid"), 90_000.0)
        self.assertEqual(self.value("CLM001|12", "cumulative_paid"), 55_000.0)

    def test_cell_history_sees_the_paste_and_its_undo(self):
        self.paste()
        self.session.undo()
        history = self.session.cell_history("claims", "CLM001|24", "cumulative_paid")
        self.assertEqual(list(history["value"]), [90_000.0, 95_000.0, 90_000.0])
        self.assertEqual(list(history["kind"])[-1], "undo")

    def test_a_later_edit_is_its_own_step(self):
        self.paste()
        self.session.set_cell("claims", self.row("CLM003|12"), "status", "Closed")
        self.session.undo()
        self.assertEqual(len(self.session.state.active), 3)  # the paste stays

    def test_invalid_cell_refuses_the_whole_paste(self):
        with self.assertRaises(ValueError):
            self.session.set_cells("claims", [
                (self.row("CLM001|12"), "cumulative_paid", 55_000),
                (self.row("CLM001|24"), "cumulative_paid", "lots"),
            ])
        self.assertEqual(self.session.state.active, [])
        self.assertEqual(len(self.session.store.events()), 2)  # the two loads only

    def test_the_same_cell_twice_is_refused(self):
        with self.assertRaises(EditRejected):
            self.session.set_cells("claims", [
                (self.row("CLM001|12"), "status", "Closed"),
                (self.row("CLM001|24"), "status", "Reopened"),  # claim-level: same cell
            ])

    def test_no_op_paste(self):
        self.assertEqual(self.session.set_cells("claims", [
            (self.row("CLM001|12"), "cumulative_paid", 50_000),
        ]), [])

    def test_exposures(self):
        events = self.session.set_cells("exposures", [
            (0, "exposure_value", 1_100_000), (1, "exposure_value", 1_300_000),
        ])
        self.assertEqual(len(events), 2)
        self.session.undo()
        self.assertEqual(self.session.state.active, [])


class TestGroupValidation(unittest.TestCase):
    def test_member_must_follow_its_group(self):
        events = [
            Event(seq=1, kind="set", entity="claims", record_key="A|12", field="status"),
            Event(seq=2, kind="setting", entity="settings", record_key="burn_cost",
                  field="tail_factor"),
            Event(seq=3, kind="set", entity="claims", record_key="B|12", field="status",
                  target_seq=1),
        ]
        with self.assertRaises(ReplayError):
            ev.group_leaders(events)

    def test_member_of_a_member_is_refused(self):
        events = [
            Event(seq=1, kind="set", entity="claims", record_key="A|12", field="status"),
            Event(seq=2, kind="set", entity="claims", record_key="B|12", field="status",
                  target_seq=1),
            Event(seq=3, kind="set", entity="claims", record_key="C|12", field="status",
                  target_seq=2),
        ]
        with self.assertRaises(ReplayError):
            ev.group_leaders(events)

    def test_leaders(self):
        events = [
            Event(seq=1, kind="set", entity="claims", record_key="A|12", field="status"),
            Event(seq=2, kind="set", entity="claims", record_key="B|12", field="status",
                  target_seq=1),
            Event(seq=3, kind="set", entity="claims", record_key="C|12", field="status",
                  target_seq=1),
            Event(seq=4, kind="set", entity="claims", record_key="D|12", field="status"),
        ]
        self.assertEqual(ev.group_leaders(events), {2: 1, 3: 1})


if __name__ == "__main__":
    unittest.main()
