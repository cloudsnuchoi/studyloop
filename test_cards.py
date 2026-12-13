from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import cards


class CardTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = sqlite3.connect(Path(temp.name) / "learn.db")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE sessions(sid TEXT PRIMARY KEY, course TEXT, active INTEGER, step TEXT);
            INSERT INTO sessions VALUES ('s','물리',1,'');
            CREATE TABLE practice(id INTEGER PRIMARY KEY, sid TEXT, course TEXT, concept TEXT,
                outcome TEXT, ts INTEGER, due INTEGER, event TEXT UNIQUE);
            CREATE INDEX topic ON practice(course,concept,id);
        """)
        self.course = "물리"

    def attempt(self, outcome, step="", concept="관성"):
        self.db.execute("UPDATE sessions SET step=? WHERE sid='s'", (step,))
        return self.db.execute("""
            INSERT INTO practice VALUES (NULL,'s',?,?,?,100,700,NULL)
        """, (self.course, concept, outcome)).lastrowid

    def test_backfill_reopens_and_resolves_mistakes_once(self):
        wrong = self.attempt("wrong")
        hint = self.attempt("hint")
        correct = self.attempt("correct")
        again = self.attempt("wrong", "Current session step")
        self.db.commit()
        cards.initialize(self.db)
        self.assertFalse(self.db.in_transaction)
        cards.initialize(self.db)
        cards.sync(self.db, wrong)
        cards.sync(self.db, correct)
        card, = cards.list_cards(self.db, self.course)
        self.assertEqual((card["wrong"], card["last"], card["draft"]), (2, "wrong", True))
        self.assertEqual(card["back"], "연습 문제를 다시 보고 올바른 풀이 과정을 적어 보세요.")
        self.assertEqual([tuple(row) for row in self.db.execute(
            "SELECT practice_id,hint,resolved_by FROM card_mistakes ORDER BY practice_id"
        )], [(wrong, "", correct), (hint, "", correct), (again, "", None)])

    def test_live_mistake_uses_step_and_can_be_edited_and_resolved(self):
        cards.initialize(self.db)
        self.db.execute("BEGIN IMMEDIATE")
        attempt = self.attempt("hint", "Compare the net force")
        with self.assertRaises(ValueError):
            cards.sync(self.db, attempt, source="힘.pdf", page=0)
        cards.sync(self.db, attempt, source="힘.pdf", page=1)
        draft, = cards.list_cards(self.db, self.course)
        self.assertEqual(draft["front"], "‘관성’ 개념을 설명하고 연습에서 틀린 부분을 바로잡아 보세요.")
        self.assertEqual(draft["back"], "힌트: Compare the net force")
        self.assertEqual((draft["source"], draft["page"], draft["wrong"]), ("힘.pdf", 1, 0))
        self.assertTrue(draft["draft"])

        self.assertEqual(cards.upsert(self.db, self.course, "뉴턴의 첫 법칙", "Question?", "Answer",
                                      "힘.pdf", 1, draft["id"]), draft["id"])
        wrong = self.attempt("wrong", "A different hint")
        cards.sync(self.db, wrong)
        cards.sync(self.db, wrong)
        correct = self.attempt("correct")
        cards.sync(self.db, correct)
        card, = cards.list_cards(self.db, self.course)
        self.assertEqual((card["back"], card["draft"], card["wrong"], card["last"]),
                         ("Answer", False, 1, "correct"))
        self.assertEqual([row[0] for row in self.db.execute(
            "SELECT resolved_by FROM card_mistakes ORDER BY practice_id"
        )], [correct, correct])
        self.db.rollback()
        self.assertEqual(cards.list_cards(self.db, self.course), [])
        self.assertEqual(self.db.execute("SELECT count(*) FROM card_mistakes").fetchone()[0], 0)

    def test_explicit_question_completes_draft_and_correct_can_add_question(self):
        cards.initialize(self.db)
        cards.sync(self.db, self.attempt("wrong", "old hint"), source="old.pdf", page=12)
        draft, = cards.list_cards(self.db, self.course)
        cards.sync(self.db, self.attempt("correct"), "Why?", "Because.", source="new.pdf")
        cards.sync(self.db, self.attempt("correct", concept="에너지"), "What?", "Energy.")
        card, bank = cards.list_cards(self.db, self.course)
        self.assertEqual((card["id"], card["front"], card["source"], card["page"], card["draft"]),
                         (draft["id"], "Why?", "new.pdf", None, False))
        self.assertEqual((bank["concept"], bank["wrong"], bank["draft"], bank["last"]),
                         ("에너지", 0, False, "correct"))

    def test_distinct_questions_for_the_same_concept(self):
        cards.initialize(self.db)
        for prompt in ("Why?", "When?"):
            cards.sync(self.db, self.attempt("wrong"), prompt, "Answer.")
        cards.sync(self.db, self.attempt("correct"))
        questions = cards.list_cards(self.db, self.course)
        self.assertEqual([(row["front"], row["wrong"], row["last"]) for row in questions],
                         [("Why?", 1, "correct"), ("When?", 1, "correct")])

    def test_explicit_questions_with_distinct_fronts_on_one_concept(self):
        cards.initialize(self.db)
        first = self.attempt("wrong")
        cards.sync(self.db, first, "관성이란?", "운동 상태를 유지하는 성질")
        second = self.attempt("hint")
        cards.sync(self.db, second, "관성의 일상 예는?", "급정거할 때 몸이 앞으로 쏠린다")
        cards.sync(self.db, second, "관성의 일상 예는?", "급정거할 때 몸이 앞으로 쏠린다")
        correct = self.attempt("correct")
        cards.sync(self.db, correct, "질량과 관성의 관계는?", "질량이 클수록 관성이 크다")
        first_card, second_card, third_card = cards.list_cards(self.db, self.course)
        self.assertEqual([card["front"] for card in (first_card, second_card, third_card)],
                         ["관성이란?", "관성의 일상 예는?", "질량과 관성의 관계는?"])
        self.assertEqual([tuple(row) for row in self.db.execute(
            "SELECT practice_id,card_id,resolved_by FROM card_mistakes ORDER BY practice_id"
        )], [(first, first_card["id"], correct), (second, second_card["id"], correct)])

    def test_reviews_are_idempotent_and_retry_keeps_day_schedule_separate(self):
        cards.initialize(self.db)
        cards.sync(self.db, self.attempt("wrong"), "Inertia?", "Resistance to acceleration")
        card, = cards.list_cards(self.db, self.course)
        card_id = card["id"]
        with patch("cards.time.time", return_value=1000):
            again = cards.review(self.db, self.course, card_id, "again", "first")
        with patch("cards.time.time", return_value=1060):
            learned = cards.review(self.db, self.course, card_id, "good", "learned")
        with patch("cards.time.time", return_value=1120):
            early = cards.review(self.db, self.course, card_id, "easy", "early")
            replay = cards.review(self.db, self.course, card_id, "easy", "first")
        with patch("cards.time.time", return_value=learned["due"]):
            delayed = cards.review(self.db, self.course, card_id, "good", "delayed")
        self.assertEqual((again["due"], learned["due"], early["due"]), (1060, 87460, 87460))
        self.assertEqual(replay, again)
        self.assertEqual((early["stability"], delayed["stability"]), (1.0, 2.0))
        self.assertGreater(early["retrievability"], 0)
        self.assertLess(early["retrievability"], learned["retrievability"])
        self.assertEqual((delayed["last"], delayed["wrong"]), ("wrong", 1))
        self.assertEqual(self.db.execute("SELECT count(*) FROM practice").fetchone()[0], 1)
        self.assertEqual([tuple(row) for row in self.db.execute(
            "SELECT rating,short_retry FROM card_reviews ORDER BY rowid"
        )], [("again", 1), ("good", 1), ("easy", 1), ("good", 0)])
        with self.assertRaises(ValueError):
            cards.review(self.db, "other", card_id, "good", "mismatched")

    def test_queue_orders_due_first_and_preserves_course_boundaries(self):
        cards.initialize(self.db)
        first = cards.upsert(self.db, self.course, "a", "A?", "A")
        second = cards.upsert(self.db, self.course, "b", "B?", "B")
        cards.upsert(self.db, "other", "a", "A?", "A")
        with patch("cards.time.time", return_value=100):
            cards.review(self.db, self.course, first, "easy", "event")
            self.assertEqual([row["id"] for row in cards.list_cards(self.db, self.course)],
                             [second, first])
            with self.assertRaises(ValueError):
                cards.upsert(self.db, "other", "a", "A?", "change", card_id=first)

    def test_anki_tsv_utf8_round_trip_and_bulk_rollback(self):
        cards.initialize(self.db)
        front = '# 힘\t"무엇?"\r\nemoji 🌍'
        back = '뉴턴\n<script>plain text</script>\t"답"'
        with self.assertRaises(ValueError):
            cards.upsert(self.db, self.course, "힘", front, back, "교과서.pdf", 0)
        cards.upsert(self.db, self.course, "힘", front, back, "교과서.pdf", 1)
        cards.sync(self.db, self.attempt("hint", "한국어 단서"))
        exported = cards.export_tsv(self.db, self.course)
        self.assertTrue(exported.startswith("#separator:tab\n#html:false\n"))
        self.assertEqual(cards.import_tsv(self.db, "copy", exported.encode("utf-8").decode()), 2)
        for original, copied in zip(cards.list_cards(self.db, self.course),
                                    cards.list_cards(self.db, "copy")):
            for key in ("front", "back", "concept", "source", "page", "draft"):
                self.assertEqual(original[key], copied[key])
        anki = ('\ufeff#separator:Tab\n#guid column:1\n#notetype column:2\n#deck column:3\n'
                '#tags column:6\nGUID\tBasic\tDeck\t"한국어?"\t"답"\ttag\n')
        self.assertEqual(cards.import_tsv(self.db, "Anki", anki), 1)
        self.assertEqual(cards.list_cards(self.db, "Anki")[0]["back"], "답")
        with self.assertRaises(ValueError):
            cards.import_tsv(self.db, "Anki", 'valid\tfirst\n"unterminated\tfield')
        self.assertEqual(len(cards.list_cards(self.db, "Anki")), 1)
        invalid_page = exported.replace('"교과서.pdf"\t"1"', '"교과서.pdf"\t"0"')
        with self.assertRaises(ValueError):
            cards.import_tsv(self.db, "invalid page", invalid_page)
        self.assertEqual(cards.list_cards(self.db, "invalid page"), [])


if __name__ == "__main__":
    unittest.main()
