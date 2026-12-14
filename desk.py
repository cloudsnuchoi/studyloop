"""Loopback-only StudyLoop workbench. One server is scoped to one learner/course."""
import csv
import hashlib
import http.server
import json
from pathlib import Path
import secrets
import sqlite3
import sys
import time
from urllib.parse import unquote
import webbrowser

import cards
import learning

MAX_PDF = 80 * 1024**2
MAX_JSON = 5 * 1024**2


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS materials(
        course TEXT PRIMARY KEY, name TEXT NOT NULL, digest TEXT NOT NULL)""")


def load_pdf(root, db, course, name, data):
    name = Path(name).name.strip()
    if not name.lower().endswith(".pdf") or len(name)>240 or not data.startswith(b"%PDF-"):
        raise ValueError("PDF 형식과 파일 이름을 확인해 주세요.")
    if len(data) > MAX_PDF:
        raise ValueError("PDF는 80MB까지 지원합니다.")
    folder = root / "materials"
    folder.mkdir(exist_ok=True, mode=0o700)
    key = hashlib.sha256(data).hexdigest()
    dest = folder / key
    if not dest.exists():
        tmp = folder / secrets.token_hex(16)
        try:
            tmp.write_bytes(data)
            tmp.replace(dest)
        finally:
            tmp.unlink(missing_ok=True)
    db.execute("INSERT OR REPLACE INTO materials VALUES(?,?,?)", (course, name, key))


def state(app, db, course):
    pdf = db.execute("SELECT name FROM materials WHERE course=?", (course,)).fetchone()
    items = db.execute("""SELECT concept,outcome,ts,due FROM practice
        WHERE course=? ORDER BY id DESC LIMIT 100""", (course,))
    return dict(course=course, profile=app.profile(db), pdf=pdf[0] if pdf else None,
                cards=cards.list_cards(db, course), practice=[dict(r) for r in items],
                stats=learning.stats(db, course), policy=app.guidance(db, course))


def action(db, course, body):
    op = body["op"]
    if op in ("rate", "card") and body.get("id") is not None and type(body["id"]) is not int:
        raise ValueError("카드 번호 오류")
    if op == "rate":
        if not isinstance(body["event"],str) or not 1 <= len(body["event"]) <= 128:
            raise ValueError("복습 ID 오류")
        cards.review(db, course, body["id"], body["rating"], body["event"])
    elif op == "card":
        page = body.get("page")
        if page is not None and (type(page) is not int or not 1 <= page <= 100000):
            raise ValueError("쪽 번호 오류")
        pdf = db.execute("SELECT name FROM materials WHERE course=?", (course,)).fetchone()
        cards.upsert(db, course, body["concept"],body["front"],body["back"],
                     source=pdf[0] if pdf and page else "", page=page,card_id=body.get("id"))
    elif op == "experiment" and type(body.get("enabled")) is bool:
        learning.set_enabled(db, course, body["enabled"])
    elif op == "import" and isinstance(body["text"],str):
        cards.import_tsv(db,course,body["text"])
    else:
        raise ValueError("지원하지 않는 요청")


class Desk(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, data, status=200, mime=None):
        if mime is None:
            mime = "application/json; charset=utf-8"
            data = json.dumps(data,ensure_ascii=False,allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type",mime)
        self.send_header("Content-Length",str(len(data)))
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Referrer-Policy","no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; img-src data: blob:; frame-src blob:; object-src blob:; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.headers.get("Host")!=self.server.addr or self.path!="/":
            return self.reply({},404)
        self.reply((Path(__file__).parent/"web"/"desk.html").read_bytes(),mime="text/html; charset=utf-8")

    def do_POST(self):
        server = self.server
        if (self.headers.get("Host")!=server.addr or self.headers.get("Origin")!="http://"+server.addr
                or self.path not in ("/api","/pdf")
                or not secrets.compare_digest(self.headers.get("Authorization","").encode(),
                                              ("Bearer "+server.token).encode())):
            return self.reply({},403)
        course, app = server.course, server.app
        try:
            length = int(self.headers.get("Content-Length",0))
            if not 0 < length <= (MAX_PDF if self.path=="/pdf" else MAX_JSON):
                return self.reply({"error":"파일 크기를 확인하세요."},413)
            data = self.rfile.read(length)
            if len(data)!=length:
                return self.reply({},400)
            body = json.loads(data) if self.path=="/api" else dict(op="upload")
            op = body["op"]
            mime = None
            with app.connect(readonly=op in ("pdf","export","state")) as db:
                if op=="pdf":
                    obj=db.execute("SELECT digest FROM materials WHERE course=?",(course,)).fetchone()
                    if not obj:
                        return self.reply({},404)
                    payload=(app.ROOT/"materials"/obj[0]).read_bytes()
                    mime="application/pdf"
                elif op=="export":
                    payload=cards.export_tsv(db,course).encode()
                    mime="text/plain; charset=utf-8"
                else:
                    if self.path=="/pdf":
                        load_pdf(app.ROOT,db,course,unquote(self.headers.get("X-Filename","")),data)
                    elif op!="state":
                        action(db,course,body)
                    payload=state(app,db,course)
            self.reply(payload,mime=mime)
        except (csv.Error,TypeError,KeyError,ValueError,IndexError,AttributeError,OverflowError,RecursionError):
            self.reply({"error":"입력값, 파일 형식 또는 카드 번호를 확인하세요."},400)
        except (OSError,sqlite3.Error):
            self.reply({"error":"저장소를 확인한 뒤 다시 시도하세요."},503)


def single_attachment():
    """Only a single, regular attachment in the current Happy task is unambiguous."""
    here = Path.cwd().resolve()
    if here.parent not in (Path.home().resolve()/'Happy/Tasks', Path.home().resolve()/'happy/tasks'):
        return None
    folder = here/'.context'
    if folder.is_symlink() or not folder.is_dir():
        return None
    candidates = [f for f in folder.iterdir() if f.suffix.lower()=='.pdf']
    if len(candidates) != 1:
        return None
    item = candidates[0]
    if not item.is_symlink() and item.is_file():
        return item
    return None


def attach_material(root, db, course, pdf=None):
    explicit = pdf is not None
    if not explicit and db.execute("SELECT 1 FROM materials WHERE course=?", (course,)).fetchone():
        return
    try:
        if not explicit:
            pdf = single_attachment()
        if pdf is None:
            return
        if pdf.stat().st_size > MAX_PDF:
            raise ValueError("PDF는 80MB까지 지원합니다.")
        load_pdf(root, db, course, pdf.name, pdf.read_bytes())
    except (ValueError, OSError):
        if explicit:
            raise
        print("첨부 자료를 열지 못했습니다. 워크벤치에서 PDF를 선택하세요.", file=sys.stderr)


def serve(app,course,pdf=None,browser=True):
    if not course.strip() or len(course)>80:
        raise ValueError("과목 이름 오류")
    with app.connect() as db:
        attach_material(app.ROOT, db, course, pdf)
    with app.LocalServer(("127.0.0.1",0),Desk) as srv:
        srv.addr="127.0.0.1:%d"%srv.server_port
        srv.token=secrets.token_urlsafe(32)
        srv.app,srv.course,srv.timeout=app,course,1
        url="http://"+srv.addr+"/#"+srv.token
        print(url,flush=True)
        if browser:
            webbrowser.open(url)
        end=time.monotonic()+8*3600
        while time.monotonic()<end:
            srv.handle_request()
