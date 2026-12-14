import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import studyloop as app


def assessment(ms=1):
    events = [dict(id=k, answer='0.5' if k.startswith('interaction') else '1', ms=ms)
              for k in sorted(app.WEB_IDS)]
    return dict(events=events, preferences={}, next='chat')


def completed():
    state = app.save_test(assessment())
    with app.connect() as db:
        for answer in [1, 1]:
            state = app.calibrate(db, state['onboarding']['key'], answer)
    return state


class Onboarding(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.env = dict(os.environ, HOME=folder.name)
        root = patch.object(app, 'ROOT', Path(folder.name)/'.studyloop')
        root.start()
        self.addCleanup(root.stop)

    def cli(self, *args):
        return json.loads(subprocess.check_output([sys.executable, str(app.HERE), *args],env=self.env))

    def test_first_install_resume_and_new_session(self):
        for cmd in [('start','A','history'), ('choose','A'), ('record','A','tax','wrong'), ('desk','history')]:
            self.assertEqual(self.cli(*cmd)['onboarding']['stage'], 'web')
        self.assertIn('onboard',app.read_turn('A','시험공부하자'))
        with self.assertRaises(ValueError):
            app.save_test(dict(assessment(), events=assessment()['events'][:-1]))
        first = app.save_test(assessment())['onboarding']
        self.assertEqual(first['number'],1)
        self.assertIn(first['question'],app.read_turn('A','완료'))
        self.assertEqual(self.cli('start','A','history')['onboarding'],first)
        second = self.cli('calibrate',first['key'],'2')['onboarding']
        self.assertEqual(second['number'],2)
        self.assertEqual(self.cli('onboard','--no-browser')['onboarding'],second)
        with app.connect() as db, self.assertRaises(ValueError):
            app.calibrate(db,first['key'],1)
        self.assertEqual(self.cli('start','B','math')['onboarding'],second)
        ready = self.cli('calibrate',second['key'],'2')
        self.assertEqual(ready['preferences']['interaction'],'independent')
        self.assertEqual(ready['onboarding']['stage'],'ready')
        self.assertEqual(self.cli('onboard')['onboarding'],ready['onboarding'])
        self.assertIn('next_strategy',self.cli('start','B','math'))
        self.assertIn(ready['onboarding']['feedback'],app.read_turn('B','시험공부하자'))
        self.assertIn('SVEG',app.read_turn('C','시험공부하자'))
        self.assertEqual(self.cli('--learner','another','profile')['onboarding']['stage'],'web')
        with app.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM practice').fetchone()[0],0)

    def test_retry_and_reassessment(self):
        ready = completed()
        self.assertEqual(app.save_test(assessment()),ready)
        self.cli('start','A','history')
        fresh = app.save_test(assessment(2))
        self.assertEqual(fresh['onboarding']['number'],1)
        with app.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM learning_pending').fetchone()[0],0)
