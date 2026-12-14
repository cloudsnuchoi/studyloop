"""Exercise the policy against Studyloop-shaped practice data in temporary SQLite."""

import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import learning


class LearningTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "learn.db"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE practice(id INTEGER PRIMARY KEY, sid TEXT, course TEXT, concept TEXT,
                outcome TEXT, ts INTEGER, due INTEGER, event TEXT UNIQUE);
            CREATE INDEX topic ON practice(course, concept, id);
        """)
        learning.initialize(self.db)
        self.db.execute("BEGIN IMMEDIATE")

    def practice(self, outcome="correct", *, sid="A", course="math", concept="slope",
                 ts=100, due=None):
        return self.db.execute(
            "INSERT INTO practice(sid, course, concept, outcome, ts, due) VALUES(?,?,?,?,?,?)",
            (sid, course, concept, outcome, ts, ts + 86400 if due is None else due),
        ).lastrowid

    def stats(self, course="math"):
        return learning.stats(self.db, course)

    def test_cold_start_and_persistent_assignment(self):
        state = self.stats()
        self.assertTrue(state["enabled"])
        self.assertEqual(state["revision"], 0)
        self.assertEqual(state["history"], [])
        self.assertEqual(set(state["weights"]), {"recall", "contrast", "worked"})
        for strategy, weight in state["weights"].items():
            self.assertAlmostEqual(weight, 1 / 3)
            self.assertEqual(state["scores"][strategy], dict(alpha=2.0, beta=2.0, n=0, mean=0.5))

        with patch("learning.random.random", return_value=0.0):
            prompt = learning.assign(self.db, "A", "math")
        self.assertTrue(prompt["explore"])
        self.assertAlmostEqual(prompt["probability"], 1 / 3)
        self.assertRegex(prompt["instruction"], "[가-힣]")
        self.db.commit()
        learning.initialize(self.db)
        with sqlite3.connect(self.path) as reopened:
            self.addCleanup(reopened.close)
            reopened.row_factory = sqlite3.Row
            reopened.execute("BEGIN IMMEDIATE")
            self.assertEqual(learning.assign(reopened, "A", "math"), prompt)
            self.assertNotEqual(learning.assign(reopened, "B", "math")["id"], prompt["id"])
            self.assertNotEqual(learning.assign(reopened, "A", "history")["id"], prompt["id"])

    def test_legacy_record_and_assignment_replay(self):
        legacy = self.practice(ts=90)
        self.db.commit()
        learning.initialize(self.db)
        self.db.execute("BEGIN IMMEDIATE")
        self.assertEqual(self.stats()["history"], [])
        prompt = learning.assign(self.db, "A", "math")
        learning.observe(self.db, legacy)
        row = self.stats()["history"][0]
        self.assertEqual(row, dict(id=legacy, concept="slope", strategy="unknown", outcome="correct",
                                   kind="practice", ts=90, before=0.0, after=0.0, probability=None))
        self.assertEqual(self.stats()["revision"], 0)
        self.assertEqual(learning.assign(self.db, "A", "math"), prompt)

        measured = self.practice()
        learning.observe(self.db, measured, prompt["strategy"], assignment=prompt)
        state = self.stats()
        row = state["history"][0]
        self.assertEqual(row["strategy"], prompt["strategy"])
        self.assertEqual(row["probability"], prompt["probability"])
        self.assertEqual(row["before"], prompt["probability"])
        self.assertGreater(row["after"], row["before"])
        self.assertEqual(state["revision"], 1)
        new_prompt = learning.assign(self.db, "A", "math")
        self.assertNotEqual(new_prompt["id"], prompt["id"])
        learning.observe(self.db, measured, "worked", "review", new_prompt["id"])
        self.assertEqual(self.stats(), state)
        self.assertEqual(learning.assign(self.db, "A", "math"), new_prompt)

    def test_pending_does_not_prove_delivery(self):
        prompt = learning.assign(self.db, 'A', 'math')
        learning.observe(self.db, self.practice())
        self.assertEqual(self.stats()['revision'], 0)
        learning.observe(self.db, self.practice(), prompt['strategy'])
        self.assertIsNone(self.stats()['history'][0]['probability'])

    def test_override_and_mismatched_assignment(self):
        first = learning.assign(self.db, "A", "math")
        second = learning.assign(self.db, "B", "math")
        learning.observe(self.db, self.practice(sid="B"), assignment=first)
        self.assertEqual(self.stats()["history"][0]["strategy"], "unknown")
        self.assertEqual(learning.assign(self.db, "B", "math"), second)

        chosen = next(strategy for strategy in self.stats()["weights"] if strategy != first["strategy"])
        learning.observe(self.db, self.practice("wrong"), chosen, assignment=first["id"])
        state = self.stats()
        row = state["history"][0]
        self.assertEqual(row["strategy"], chosen)
        self.assertIsNone(row["probability"])
        self.assertLess(row["after"], row["before"])
        self.assertEqual(state["scores"][first["strategy"]]["n"], 0)
        self.assertNotEqual(learning.assign(self.db, "A", "math")["id"], first["id"])

    def test_practice_transfer_and_delayed_review_have_distinct_evidence(self):
        learning.observe(self.db, self.practice(due=90000), "recall")
        original = self.stats()["history"][0]
        learning.observe(self.db, self.practice("hint", concept="ratio"), "recall", "transfer")
        learning.observe(self.db, self.practice(ts=88000, due=90000), "recall", "review")
        learning.observe(self.db, self.practice(ts=90000), "recall", "review")
        # The due review at 90000 was too close to the last exposure at 88000.
        learning.observe(self.db, self.practice(ts=176400), "recall", "review")
        state = self.stats()
        score = state["scores"]["recall"]
        self.assertEqual(score["n"], 5)
        self.assertAlmostEqual(score["alpha"], 2 + 3 * 0.35 + 0.65 * 0.25 + 1)
        self.assertAlmostEqual(score["beta"], 2 + 0.65 * 0.75)
        self.assertEqual([row["kind"] for row in state["history"]],
                         ["review", "review", "review", "transfer", "practice"])
        self.assertEqual(state["history"][-1], original)

    def test_policy_adapts_with_exploration_and_weak_private_pooling(self):
        pending = learning.assign(self.db, "A", "other")
        for i in range(36):
            learning.observe(self.db, self.practice(concept="local", ts=100 + i), "worked", "transfer")
            learning.observe(self.db, self.practice("wrong", concept="local", ts=100 + i), "contrast")
        state = self.stats()
        weights = state["weights"]
        self.assertAlmostEqual(sum(weights.values()), 1)
        self.assertGreater(weights["worked"], weights["recall"])
        self.assertGreater(weights["recall"], weights["contrast"])
        self.assertTrue(all(weight >= 0.06 for weight in weights.values()))
        self.assertEqual(learning.assign(self.db, "A", "other"), pending)
        with patch("learning.random.random", return_value=0.99), patch(
            "learning.random.choices", return_value=["worked"]
        ) as choose:
            prompt = learning.assign(self.db, "B", "math")
        self.assertFalse(prompt["explore"])
        self.assertEqual(prompt["probability"], weights["worked"])
        self.assertAlmostEqual(choose.call_args.kwargs["weights"][2], (weights["worked"] - 0.06) / 0.82)

        other = self.stats("other")
        self.assertEqual(other["history"], [])
        self.assertNotIn("local", json.dumps(other))
        self.assertEqual(other["scores"]["worked"]["n"], 0)
        self.assertGreater(other["weights"]["worked"], 1 / 3)
        self.assertAlmostEqual(other["scores"]["worked"]["alpha"], 3.0)
        self.assertLess(other["weights"]["worked"], weights["worked"])
        learning.observe(self.db, self.practice(course="other"), pending["strategy"], assignment=pending["id"])
        row = self.stats("other")["history"][0]
        self.assertEqual(row["probability"], pending["probability"])
        self.assertEqual(row["before"], other["weights"][pending["strategy"]])

    def test_disabled_freezes_evidence_and_resumes(self):
        old = learning.assign(self.db, "A", "math")
        before = self.stats()["scores"]
        learning.set_enabled(self.db, "math", False)
        learning.set_enabled(self.db, "math", False)
        off = self.stats()
        self.assertEqual(off["revision"], 1)
        self.assertFalse(off["enabled"])
        self.assertTrue(self.stats("other")["enabled"])
        self.assertEqual(off["weights"], dict(recall=1.0, contrast=0.0, worked=0.0))
        prompt = learning.assign(self.db, "A", "math")
        self.assertEqual((prompt["strategy"], prompt["probability"], prompt["explore"]),
                         ("recall", 1.0, False))
        self.assertNotEqual(old["id"], prompt["id"])
        learning.observe(self.db, self.practice(), assignment=prompt["id"])
        self.assertEqual(self.stats()["scores"], before)
        self.assertEqual(self.stats()["revision"], 1)
        learning.set_enabled(self.db, "math", True)
        learning.observe(self.db, self.practice(), "recall")
        self.assertEqual(self.stats()["scores"]["recall"]["n"], 1)
        self.assertEqual(self.stats()["revision"], 3)

    def test_rejects_invalid_input_and_rolls_back_with_practice(self):
        prompt = learning.assign(self.db, "A", "math")
        self.db.commit()
        self.db.execute("BEGIN IMMEDIATE")
        with self.assertRaises(ValueError):
            learning.observe(self.db, 123)
        pid = self.practice()
        with self.assertRaises(ValueError):
            learning.observe(self.db, pid, "diagram")
        with self.assertRaises(ValueError):
            learning.observe(self.db, pid, kind="diagram")
        self.assertEqual(learning.assign(self.db, "A", "math"), prompt)
        learning.observe(self.db, pid)
        self.db.rollback()
        self.db.execute("BEGIN IMMEDIATE")
        self.assertEqual(self.stats()["history"], [])
        self.assertEqual(learning.assign(self.db, "A", "math"), prompt)
        self.assertEqual(self.db.execute("SELECT count(*) FROM practice").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
