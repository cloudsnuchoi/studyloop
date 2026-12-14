import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import studyloop as app
from test_onboarding import completed, assessment


class TestLoop(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        root = patch.object(app, 'ROOT', self.home / '.studyloop')
        root.start()
        self.addCleanup(root.stop)

    def send(self, host, sid, text):
        data = json.dumps(dict(session_id=sid, prompt=text))
        return json.loads(subprocess.check_output(
            [sys.executable, str(app.HERE), "hook", host], input=data, text=True,
            env=dict(os.environ, HOME=str(self.home))))

    def test_two_open_sessions(self):
        completed()
        self.assertFalse(self.send('claude', 'A', 'fix README'))
        a = self.send('claude', 'A', '기말고사 공부')['hookSpecificOutput']
        self.assertEqual(a['hookEventName'], 'UserPromptSubmit')
        b = self.send('gemini', 'B', '경제학 복습')['hookSpecificOutput']
        self.assertEqual(b['hookEventName'], 'BeforeAgent')
        with app.connect() as db:
            app.session(db, 'claude:A', 'biology')
            app.record(db, 'claude:A', 'ATP', 'wrong', '세포호흡')
            app.session(db, 'gemini:B', 'economics')
            app.record(db, 'gemini:B', 'GDP', 'correct', '물가')
        self.send('gemini', 'B', '앞으로 그림으로 해줘')
        out = self.send('claude', 'A', '다음')['hookSpecificOutput']['additionalContext']
        for item in ('간단한 도식', 'ATP', '세포호흡', 'v4'):
            self.assertIn(item, out)
        for item in ('GDP', '물가'):
            self.assertNotIn(item, out)
        self.send('claude', 'A', '공부 종료')
        self.assertFalse(self.send('claude', 'A', '다음'))

    def test_review_and_replay(self):
        with app.connect() as db:
            a = app.session(db,'A','국어')
            b = app.session(db,'B','국어')
            with patch('time.time', return_value=100):
                app.record(db,'A','개념','correct','비공개','attempt1')
                app.record(db,'A','개념','wrong','중복','attempt1')
            with patch('time.time', return_value=86501):
                self.assertTrue(app.snapshot(db,b)['recent'][0]['review'])
                self.assertFalse(app.snapshot(db,b)['step'])
                app.record(db,'B','개념','correct')
            self.assertEqual(db.execute('SELECT due FROM practice ORDER BY id DESC').fetchone()[0], 86501+172800)
            self.assertEqual(app.session(db, 'A')['step'], '비공개')
            self.assertEqual(app.snapshot(db,a)['recent'][0]['result'], 'correct')

    def test_profile(self):
        data = assessment()
        self.assertEqual(app.save_test(data)['revision'],1)
        self.assertEqual(app.save_test(data)['revision'],1)
        with app.connect() as db:
            app.prefer(db,'order','principle')
            self.assertIn('원리 먼저',app.turn(db,'test','테스트 완료'))
            self.assertFalse(app.profile(db)['follow'])
        for bad in [None, {}, dict(data, preferences={'order':'bad'}), dict(data,events=[{}])]:
            with self.assertRaises(ValueError):
                app.save_test(bad)

    def test_read_without_writer_lock(self):
        completed()
        with app.connect() as db:
            app.session(db,"reading","스터디")
        with app.connect() as writer:
            self.assertIn("스터디",app.read_turn("reading","다음"))
        self.assertIn("짧은 글",app.read_turn("reading","앞으로 글로 해줘"))
        self.assertIn("종료",app.read_turn("reading","공부 종료"))

    def test_brief_guidance_is_profile_specific(self):
        completed()
        with app.connect() as db:
            app.session(db, "room", "통계학")
            app.prefer(db, "length", "short")
            self.assertIn('180자', app.turn(db, "room", "다음"))
            app.prefer(db, "length", "detailed")
            self.assertNotIn('180자', app.turn(db, "room", "다음"))

    def test_parallel(self):
        commands = [('length','short'), ('format','diagram'), ('order','principle')]
        procs = [subprocess.Popen([sys.executable, str(app.HERE),'prefer',*c],
                 env=dict(os.environ,HOME=str(self.home)),stdout=subprocess.DEVNULL) for c in commands]
        self.assertEqual([p.wait() for p in procs],[0]*3)
        with app.connect() as db:
            self.assertEqual(app.profile(db)['preferences'],dict(commands))


class Types(unittest.TestCase):
    def test_all_codes(self):
        import itertools
        codes = set()
        for answers in itertools.product(('1', '0'), repeat=4):
            kind = app.classify([dict(id=k+'1', answer=v) for k,v in zip(app.OPTIONS,answers)])
            codes.add(kind['code'])
        self.assertEqual(len(codes),16)

    def test_ties(self):
        kind = app.classify([dict(id="length1", answer="0.75"),dict(id="length2", answer="1"),
                             dict(id="format1", answer="0.5"),dict(id="order1", answer="skip")])
        self.assertEqual(kind["first_percent"], dict(S=88,V=50,E=None,G=None))
        self.assertEqual(kind["code"], 'SVEG')
        self.assertEqual(len(kind['provisional']),3)


class Adaptive(unittest.TestCase):
    def test_difficulty_and_recovery(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(app,'ROOT',Path(tmp)), app.connect() as db:
            row = app.session(db,'A','history')
            other = app.session(db,'B','math')
            for i, result in enumerate(['wrong','hint','correct','correct','correct']):
                app.record(db,'A','tax',result,event=str(i))
                state=app.snapshot(db,row)
                self.assertEqual(state['policy']['mode'], ['hint','example','check','check','transfer'][i])
                self.assertEqual(app.snapshot(db,other)['policy']['mode'],'baseline')
            self.assertEqual(state['policy']['attempts'],5)
            self.assertEqual(state['policy']['delayed'],0)
            self.assertIn('미확인',state['policy']['retention'])
            self.assertNotIn('최소 힌트 후 다시 확인',app.turn(db,'A','다음'))

    def test_early_retry_does_not_shorten_interval(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(app,'ROOT',Path(tmp)), app.connect() as db:
            row = app.session(db,'A','history')
            for t in (0, 86399, 86400):
                with patch('time.time',return_value=t):
                    app.record(db,'A','recall','correct')
            self.assertEqual(db.execute('SELECT max(due) FROM practice').fetchone()[0],259200)
            # Only one second has passed since the last exposure.
            self.assertEqual(app.snapshot(db,row)['policy']['delayed'],0)
            with patch('time.time',return_value=259200):
                app.record(db,'A','recall','correct')
            self.assertEqual(app.snapshot(db,row)['policy']['delayed'],1)
            self.assertEqual(app.snapshot(db,row)['policy']['delayed_correct'],1)
