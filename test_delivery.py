import unittest
from unittest.mock import patch
import learning
import studyloop as app
import test_end_to_end


class Delivery(unittest.TestCase):
    setUp = test_end_to_end.Integration.setUp

    def test_minji_repeated_answer(self):
        with app.connect() as db:
            q = learning.assign(db,'one','A')
            before = learning.context(db,'B')
            for _ in range(2):
                app.record(db,'one','기관','correct', assignment=q['id'], strategy='contrast',
                           support='none', cue='경공업은 관세, 기간산업은 한국 산업은행 지원', key='한국산업은행')
            self.assertEqual(app.guidance(db,'A')['recent'],['hint'])
            self.assertEqual(learning.context(db,'B'),before)
            self.assertEqual(learning.context(db,'A')['shared_revision'],0)
            self.assertEqual(db.execute('select due-ts from practice').fetchone()[0],3600)
            self.assertEqual(db.execute('select support from delivery').fetchone()[0],'shown')
            self.assertEqual(len(app.cards.list_cards(db,'A')),1)

    def test_mismatch(self):
        with app.connect() as db:
            q = learning.assign(db,'one','A')
            actual = 'worked' if q['strategy']!='worked' else 'contrast'
            app.record(db,'one','환율','correct',assignment=q['id'],strategy=actual,
                       support='none',cue='1000원에서 800원',key='평가절상')
            stats=learning.stats(db,'A')
            self.assertEqual(stats['scores'][actual]['n'],1)
            self.assertEqual(stats['scores'][q['strategy']]['n'],0)
            self.assertIsNone(stats['history'][0]['probability'])
            self.assertEqual(db.execute('select assigned from delivery').fetchone()[0],q['strategy'])
            self.assertGreater(learning.context(db,'B')['weights'][actual],1/3)

    def test_no_guess(self):
        with app.connect() as db:
            for method,support in [('unknown','none'),('worked','shown'),('recall','unknown')]:
                q=learning.assign(db,'one','A')
                app.record(db,'one','x','correct',assignment=q['id'],strategy=method,
                           support=support, cue='예시',key='정답')
            self.assertEqual(learning.context(db,'A')['shared_revision'],0)
            q=learning.assign(db,'one','A')
            with self.assertRaises(ValueError):
                app.record(db,'one','x','correct',assignment=q['id'])
            self.assertEqual(learning.assign(db,'one','A'),q)

    def test_hint_and_number_boundary(self):
        with app.connect() as db:
            q=learning.assign(db,'one','A')
            app.record(db,'one','평균','correct',assignment=q['id'],strategy='worked',
                       support='hint',cue='합계 150',key='5')
            self.assertEqual(app.guidance(db,'A')['recent'],['hint'])
            self.assertAlmostEqual(db.execute('select success from learning_history').fetchone()[0],.35*.25)

    def test_cli_rejects_stale_format_without_consuming(self):
        with app.connect() as db:
            q = learning.assign(db,'one','A')
        argv = ['studyloop','record','one','기관','correct','--assignment',q['id']]
        for extra in [[], ['--strategy','contrast','--support','none']]:
            with patch('sys.argv',argv+extra), self.assertRaises(ValueError):
                app.main()
        with app.connect() as db:
            self.assertEqual(learning.assign(db,'one','A'),q)
            self.assertEqual(db.execute('select count(*) from practice').fetchone()[0],0)

    def test_assignment_is_not_evidence_of_delivery(self):
        with app.connect() as db:
            q = learning.assign(db,'one','A')
            pid = db.execute("insert into practice values(NULL,'one','A','x','correct',1,2,NULL)").lastrowid
            learning.observe(db,pid,assignment=q)
            h = learning.stats(db,'A')['history'][0]
            self.assertEqual(h['assigned'],q['strategy'])
            self.assertEqual(h['strategy'],'unknown')
            self.assertFalse(h['credited'])
