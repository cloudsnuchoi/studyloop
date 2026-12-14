import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import studyloop as app
from test_onboarding import completed
import learning
import cards
import desk


class Integration(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        root=patch.object(app,'ROOT',Path(t.name))
        root.start()
        self.addCleanup(root.stop)
        completed()
        with app.connect() as db:
            app.session(db,'one','A')
            app.session(db,'two','B')

    def test_one_transaction(self):
        with app.connect() as db:
            initial=learning.stats(db,'A')
            allocation=learning.assign(db,'one','A')
        with self.assertRaises(RuntimeError):
            with app.connect() as db:
                app.record(db,'one','tax','wrong',assignment=allocation['id'],strategy=allocation['strategy'],support='none')
                raise RuntimeError('rollback')
        with app.connect() as db:
            self.assertEqual(learning.stats(db,'A'),initial)
            self.assertEqual(cards.list_cards(db,'A'),[])
            for _ in range(2):
                app.record(db,'one','tax','wrong',assignment=allocation['id'],strategy=allocation['strategy'],support='none',
                           front='test?', back='answer',page=20,source='a.pdf')
            state=desk.state(app,db,'A')
            self.assertEqual(len(state['practice']),1)
            self.assertEqual(len(state['stats']['history']),1)
            self.assertEqual(len(state['cards']),1)
            self.assertEqual(state['cards'][0]['page'],20)
            self.assertEqual(state['cards'][0]['wrong'],1)
            self.assertLess(state['stats']['weights'][allocation['strategy']],1/3)
            self.assertEqual(desk.state(app,db,'B')['cards'],[])
            self.assertNotIn('tax',str(learning.stats(db,'B')))
            card=state['cards'][0]
            for _ in range(2):
                desk.action(db,'A',dict(op='rate',id=card['id'],rating='again',event='same-tap'))
            self.assertEqual(learning.stats(db,'A'),state['stats'])

    def test_only_current_session_can_grade_an_assignment(self):
        with app.connect() as db:
            q = learning.assign(db, 'one', 'A')
            key = q['id']
            with self.assertRaises(ValueError):
                app.record(db, 'two', 'tax', 'correct', assignment=key)
            for event in ['first', 'retry']:
                app.record(db, 'one', 'tax', 'correct', assignment=key, event=event,strategy=q['strategy'],support='none',cue='없음',key='세금')
            self.assertEqual(learning.stats(db,'A')['revision'], 1)
            self.assertEqual(db.execute('SELECT count(*) FROM practice').fetchone()[0], 1)
            stale = learning.assign(db, 'one', 'A')['id']
            app.session(db, 'one', 'C')
            app.session(db, 'one', 'A')
            with self.assertRaises(ValueError):
                app.record(db, 'one', 'tax', 'wrong', assignment=stale)

    def test_other_subject_visible_on_next_turn_without_regrading(self):
        with app.connect() as db:
            first = learning.assign(db, 'one', 'A')
        initial = app.read_turn('one', '시험공부하자')
        self.assertIn('"shared_revision": 0', initial)
        with app.connect() as db:
            app.record(db, 'two', 'private_B', 'correct', strategy='worked')
        reply = app.read_turn('one', '다음')
        self.assertNotIn('private_B', reply)
        self.assertIn('"shared_revision": 1', reply)
        self.assertIn(first['id'], reply)
        with app.connect() as db:
            effective = learning.stats(db, 'A')
            self.assertGreater(effective['weights']['worked'], 1/3)
            self.assertIn(app.encode(effective['weights']), reply)
            self.assertEqual(effective['revision'], 0)
            self.assertEqual(learning.assign(db,'one','A'), first)
            app.record(db,'one','a','correct',assignment=first['id'],strategy=first['strategy'],support='none',cue='없음',key='답')
            prompt = learning.assign(db,'one','A')
            self.assertEqual(prompt['probability'],learning.stats(db,'A')['weights'][prompt['strategy']])

    def test_attachment_scope(self):
        folder = app.ROOT / 'Happy/Tasks/lesson/.context'
        folder.mkdir(parents=True)
        pdf = folder/'교재.pdf'
        pdf.write_bytes(b'%PDF-1.4')
        with patch('desk.Path.home', return_value=app.ROOT), patch('desk.Path.cwd', return_value=folder.parent), app.connect() as db:
            desk.attach_material(app.ROOT, db, 'A')
            self.assertEqual(desk.state(app, db, 'A')['pdf'],pdf.name)
            other = folder/'extra.pdf'
            other.write_bytes(b'%PDF-2.0')
            desk.attach_material(app.ROOT, db, 'B')
            self.assertIsNone(desk.state(app, db, 'B')['pdf'])
            desk.attach_material(app.ROOT, db, 'B', other)
            self.assertEqual(desk.state(app, db, 'B')['pdf'],other.name)
            pdf.unlink()
            desk.attach_material(app.ROOT, db, 'A')
            self.assertEqual(desk.state(app, db, 'A')['pdf'],'교재.pdf')
            pdf.symlink_to(other)
            self.assertIsNone(desk.single_attachment())
            pdf.unlink()
            other.write_bytes(b'not a PDF')
            desk.attach_material(app.ROOT, db, 'C')
            self.assertIsNone(desk.state(app, db, 'C')['pdf'])
        with patch('desk.Path.home', return_value=app.ROOT/'unrelated'), patch('desk.Path.cwd', return_value=folder.parent):
            self.assertIsNone(desk.single_attachment())

    def test_reports_while_another_session_has_write_lock(self):
        with app.connect() as db:
            app.record(db, 'one', 'tax', 'wrong', strategy='worked', front='Q', back='A')
        with app.connect(), patch.object(app, 'initialize', side_effect=AssertionError('write attempted')):
            with app.report_connection() as reader:
                self.assertEqual(learning.stats(reader, 'A')['revision'], 1)
                self.assertIn('"Q"', cards.export_tsv(reader, 'A'))

    def test_loopback(self):
        srv=app.LocalServer(('127.0.0.1',0),desk.Desk)
        srv.addr,srv.token,srv.course,srv.app=f'127.0.0.1:{srv.server_port}','localtest','A',app
        thread=threading.Thread(target=srv.serve_forever,daemon=True)
        thread.start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        def post(data, path='/api', token='localtest', origin=None):
            sock=http.client.HTTPConnection(srv.addr,timeout=4)
            try:
                sock.request("POST",path,body=data,headers={'Authorization':'Bearer '+token,
                    'Origin':origin or 'http://'+srv.addr,'X-Filename':'sample.pdf'})
                r=sock.getresponse()
                return r.status,r.read()
            finally:
                sock.close()
        request=b'{"op":"state"}'
        self.assertEqual(post(request,token='bad')[0],403)
        self.assertEqual(post(request,origin='https://elsewhere.invalid')[0],403)
        self.assertEqual(post(b'hello','/pdf')[0],400)
        self.assertEqual(post(request)[0],200)
        pdf=b'%PDF-1.4\n%%EOF'
        self.assertEqual(post(pdf,'/pdf')[0],200)
        self.assertEqual(post(b'{"op":"pdf"}'),(200,pdf))
        self.assertEqual(post(b'{"op":"experiment","enabled":false}')[0],200)
        self.assertFalse(json.loads(post(request)[1])['stats']['enabled'])
        with app.connect() as db:
            self.assertIsNone(desk.state(app,db,'B')['pdf'])
