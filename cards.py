"""Personal question bank, practice mistake log, and self-graded card reviews.

Initialize after the practice schema and before BEGIN IMMEDIATE. In the practice
transaction, write the session's step before calling sync with the inserted ID.
One automatic card represents a course/concept. Explicit questions can have
different fronts for the same concept. Each wrong or hinted attempt gets its
own mistake entry, and a correct attempt resolves earlier entries for the
concept. Old practice rows have no per-attempt step, so their drafts prompt
for a correction.

Practice outcomes populate last and count actual wrong attempts. Self-grades
affect only the card scheduler and its review log. Review events are unique per
card and a replay returns the original result. This scheduler uses Anki-style
ratings and short learning steps with a separate day-scale recall schedule.

TSV uses Anki's plain-text directives and puts Front and Back first. StudyLoop
metadata follows those fields. TSV transfers questions, and schedules and logs
stay in the local database. PDF page numbers are one-based.
"""

from contextlib import contextmanager
import csv
import io
import json
import time


_DAY = 86400
_RETRY = {"again": 60, "hard": 360}
_FIELDS = "id,concept,front,back,source,page,due,stability,difficulty,wrong,last,draft,recalled_at"
_COLUMNS = ("Front", "Back", "Concept", "Source", "Page", "Draft")
_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS cards (
        id INTEGER PRIMARY KEY, course TEXT NOT NULL, concept TEXT NOT NULL,
        front TEXT NOT NULL, back TEXT NOT NULL, source TEXT NOT NULL,
        page INTEGER CHECK(page IS NULL OR (typeof(page)='integer' AND page>=1)),
        draft INTEGER NOT NULL DEFAULT 0, practice_concept TEXT,
        due INTEGER NOT NULL DEFAULT 0, stability REAL NOT NULL DEFAULT 1.0,
        difficulty REAL NOT NULL DEFAULT 5.0, recalled_at INTEGER, recall_due INTEGER,
        wrong INTEGER NOT NULL DEFAULT 0, last TEXT, last_practice_id INTEGER
    )""",
    """CREATE UNIQUE INDEX IF NOT EXISTS cards_auto ON cards(course,practice_concept)
       WHERE practice_concept IS NOT NULL""",
    "CREATE INDEX IF NOT EXISTS cards_queue ON cards(course,due,id)",
    """CREATE TABLE IF NOT EXISTS card_mistakes (
        practice_id INTEGER PRIMARY KEY REFERENCES practice(id),
        card_id INTEGER NOT NULL REFERENCES cards(id), outcome TEXT NOT NULL,
        hint TEXT NOT NULL, resolved_by INTEGER REFERENCES practice(id)
    )""",
    """CREATE INDEX IF NOT EXISTS card_open_mistakes ON card_mistakes(card_id,practice_id)
       WHERE resolved_by IS NULL""",
    """CREATE TABLE IF NOT EXISTS card_reviews (
        card_id INTEGER NOT NULL REFERENCES cards(id), event TEXT NOT NULL,
        rating TEXT NOT NULL, ts INTEGER NOT NULL, short_retry INTEGER NOT NULL,
        result TEXT NOT NULL, PRIMARY KEY(card_id,event)
    )""",
    "CREATE TABLE IF NOT EXISTS cards_backfill (id INTEGER PRIMARY KEY CHECK(id=1))",
)


@contextmanager
def _atomic(db):
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
        try:
            yield
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
        return

    db.execute("SAVEPOINT cards_operation")
    try:
        yield
    except BaseException:
        db.execute("ROLLBACK TO cards_operation")
        raise
    finally:
        db.execute("RELEASE cards_operation")


def initialize(db):
    """Set up the card tables and mirror existing practice exactly once."""
    with _atomic(db):
        for statement in _SCHEMA:
            db.execute(statement)
        if db.execute("INSERT OR IGNORE INTO cards_backfill VALUES (1)").rowcount:
            for attempt in db.execute("""
                SELECT id,course,concept,outcome FROM practice
                WHERE outcome IN ('wrong','hint','correct') ORDER BY id
            """):
                _sync(db, attempt, "", None, None, None, None)


def _text(value, name, required=True):
    if not isinstance(value, str) or "\x00" in value or (required and not value.strip()):
        raise ValueError(f"Invalid {name}")
    value.encode("utf-8")
    return value


def _page(page):
    if page is not None and (type(page) is not int or not 1 <= page <= 2**63 - 1):
        raise ValueError("PDF 실제 페이지는 1 이상의 정수여야 합니다.")
    return page


def _matching_card(db, course, concept, front):
    return db.execute("""
        SELECT id,draft FROM cards WHERE course=? AND concept=? AND front=? ORDER BY id LIMIT 1
    """, (course, concept, front)).fetchone()


def _sync(db, attempt, step, front, back, source, page):
    practice_id, course, concept, outcome = attempt
    explicit = front is not None
    automatic = db.execute("""
        SELECT id,draft FROM cards WHERE course=? AND practice_concept=?
    """, (course, concept)).fetchone()
    card = automatic
    if explicit:
        card = _matching_card(db, course, concept, front)
        if card is None and automatic and automatic[1]:
            card = automatic
    if outcome == "correct":
        if explicit:
            if card is None:
                card_id = _upsert(db, course, concept, front, back, source or "", page, None)
            else:
                card_id, draft = card
                if draft:
                    _complete_draft(db, card_id, front, back, source, page)
            db.execute("""
                UPDATE cards SET last=?,last_practice_id=?
                WHERE id=? AND (last_practice_id IS NULL OR last_practice_id<?)
            """, (outcome, practice_id, card_id, practice_id))
        db.execute("""
            UPDATE card_mistakes SET resolved_by=?
            WHERE practice_id IN (SELECT id FROM practice WHERE course=? AND concept=? AND id<?)
                AND (resolved_by IS NULL OR resolved_by>?)
        """, (practice_id, course, concept, practice_id, practice_id))
        db.execute("""
            UPDATE cards SET last=?,last_practice_id=?
            WHERE last_practice_id<? AND id IN (
                SELECT m.card_id FROM card_mistakes m JOIN practice p ON p.id=m.practice_id
                WHERE p.course=? AND p.concept=?
            )
        """, (outcome, practice_id, practice_id, course, concept))
        return
    if outcome not in ("wrong", "hint") or db.execute(
        "SELECT 1 FROM card_mistakes WHERE practice_id=?", (practice_id,)
    ).fetchone():
        return
    if not card:
        if not explicit:
            front = f"‘{concept}’ 개념을 설명하고 연습에서 틀린 부분을 바로잡아 보세요."
            back = (f"힌트: {step}" if step
                    else "연습 문제를 다시 보고 올바른 풀이 과정을 적어 보세요.")
        practice_concept = concept if automatic is None else None
        card_id = db.execute("""
            INSERT INTO cards(course,concept,front,back,source,page,draft,practice_concept)
            VALUES (?,?,?,?,?,?,?,?)
        """, (course, concept, front, back, source or "", page, not explicit, practice_concept)).lastrowid
    else:
        card_id, draft = card
        if explicit and draft:
            _complete_draft(db, card_id, front, back, source, page)
        elif draft and step:
            db.execute("UPDATE cards SET back=? WHERE id=? AND last_practice_id<?",
                       (f"힌트: {step}", card_id, practice_id))
        if source or page is not None:
            db.execute("""
                UPDATE cards SET source=CASE WHEN source='' THEN coalesce(?, '') ELSE source END,
                    page=coalesce(page,?) WHERE id=? AND (source='' OR ? IS NULL OR source=?)
            """, (source, page, card_id, source, source))
    resolved_by = db.execute("""
        SELECT id FROM practice WHERE course=? AND concept=? AND id>? AND outcome='correct'
        ORDER BY id LIMIT 1
    """, (course, concept, practice_id)).fetchone()
    db.execute("INSERT INTO card_mistakes VALUES (?,?,?,?,?)",
               (practice_id, card_id, outcome, step, resolved_by[0] if resolved_by else None))
    latest_id, latest_outcome = (resolved_by[0], "correct") if resolved_by else (practice_id, outcome)
    db.execute("UPDATE cards SET wrong=wrong+? WHERE id=?", (int(outcome == "wrong"), card_id))
    db.execute("""
        UPDATE cards SET last=?,last_practice_id=?
        WHERE id=? AND (last_practice_id IS NULL OR last_practice_id<?)
    """, (latest_outcome, latest_id, card_id, latest_id))


def _complete_draft(db, card_id, front, back, source, page):
    db.execute("""
        UPDATE cards SET front=?,back=?,draft=0,source=coalesce(?,source),
            page=CASE WHEN ? IS NOT NULL AND ?<>source THEN ? ELSE coalesce(?,page) END
        WHERE id=?
    """, (front, back, source, source, source, page, page, card_id))


def sync(db, practice_id, front=None, back=None, source=None, page=None):
    """Mirror an inserted practice row using its session's current step as a hint."""
    if (front is None) != (back is None):
        raise ValueError("Supply both front and back")
    if front is not None:
        _text(front, "front")
        _text(back, "back")
    if source is not None:
        _text(source, "source", required=False)
    _page(page)
    with _atomic(db):
        row = db.execute("""
            SELECT p.id,p.course,p.concept,p.outcome,coalesce(s.step,'')
            FROM practice AS p LEFT JOIN sessions AS s ON s.sid=p.sid AND s.course=p.course
            WHERE p.id=?
        """, (practice_id,)).fetchone()
        if row is None:
            raise ValueError("Unknown practice ID")
        _sync(db, row[:4], row[4], front, back, source, page)


def _upsert(db, course, concept, front, back, source, page, card_id, draft=False):
    values = (concept, front, back, source, page, draft)
    if card_id is None:
        row = _matching_card(db, course, concept, front)
        if row is None:
            return db.execute("""
                INSERT INTO cards(course,concept,front,back,source,page,draft) VALUES (?,?,?,?,?,?,?)
            """, (course, *values)).lastrowid
        card_id = row[0]
    if not db.execute("""
        UPDATE cards SET concept=?,front=?,back=?,source=?,page=?,draft=?
        WHERE id=? AND course=?
    """, (*values, card_id, course)).rowcount:
        raise ValueError("Unknown card in this course")
    return card_id


def upsert(db, course, concept, front, back, source="", page=None, card_id=None):
    """Save a curated question. Without an ID, match on course, concept and front."""
    for name, value in (("course", course), ("concept", concept),
                        ("front", front), ("back", back), ("source", source)):
        _text(value, name, required=name != "source")
    _page(page)
    with _atomic(db):
        return _upsert(db, course, concept, front, back, source, page, card_id)


def _public(row, now):
    (card_id, concept, front, back, source, page, due, stability, difficulty,
     wrong, last, draft, recalled_at) = row[:13]
    elapsed = max(0, now - recalled_at) / _DAY if recalled_at is not None else None
    retrievability = 0.9 ** (elapsed / stability) if elapsed is not None else 0.0
    return dict(id=card_id, concept=concept, front=front, back=back, source=source,
                page=page, due=due, stability=stability, difficulty=difficulty,
                retrievability=retrievability, wrong=wrong, last=last, draft=bool(draft))


def list_cards(db, course):
    """Return course cards in due-time order, with an ID tie break."""
    now = int(time.time())
    return [_public(row, now) for row in db.execute(
        f"SELECT {_FIELDS} FROM cards WHERE course=? ORDER BY due,id", (course,)
    )]


def _schedule(row, rating, now):
    due, stability, difficulty = row[6:9]
    recalled_at, recall_due = row[12:14]
    if recall_due is not None and now < recall_due:
        if rating == "again" or (rating == "hard" and due != recall_due):
            due = min(now + _RETRY[rating], recall_due)
        else:
            due = recall_due
        return due, stability, difficulty, recalled_at, recall_due, True

    if rating == "again" or (rating == "hard" and recall_due is None):
        if recall_due is not None:
            stability = max(1.0, stability * 0.5)
            difficulty = min(10.0, difficulty + 0.8)
        return now + _RETRY[rating], stability, difficulty, None, None, True

    if recall_due is not None:
        factor = {"hard": 1.2, "good": 2.0, "easy": 2.8}[rating]
        stability = min(365.0, stability * factor)
        change = {"hard": 0.4, "good": -0.15, "easy": -0.6}[rating]
        difficulty = min(10.0, max(1.0, difficulty + change))
    elif not due and rating == "easy":
        stability = 4.0
        difficulty -= 0.6
    due = now + round(stability * _DAY)
    return due, stability, difficulty, now, due, recall_due is None and bool(row[6])


def review(db, course, card_id, rating, event):
    """Apply a self-grade and return the card snapshot recorded for this event."""
    if rating not in ("again", "hard", "good", "easy"):
        raise ValueError("Unknown card rating")
    _text(event, "review event")
    with _atomic(db):
        row = db.execute(f"SELECT {_FIELDS},recall_due FROM cards WHERE course=? AND id=?",
                         (course, card_id)).fetchone()
        if row is None:
            raise ValueError("Unknown card in this course")
        existing = db.execute("SELECT result FROM card_reviews WHERE card_id=? AND event=?",
                              (card_id, event)).fetchone()
        if existing:
            return json.loads(existing[0])
        now = int(time.time())
        due, stability, difficulty, recalled_at, recall_due, short_retry = _schedule(row, rating, now)
        db.execute("""
            UPDATE cards SET due=?,stability=?,difficulty=?,recalled_at=?,recall_due=? WHERE id=?
        """, (due, stability, difficulty, recalled_at, recall_due, card_id))
        updated = db.execute(f"SELECT {_FIELDS} FROM cards WHERE id=?", (card_id,)).fetchone()
        result = _public(updated, now)
        db.execute("INSERT INTO card_reviews VALUES (?,?,?,?,?,?)",
                   (card_id, event, rating, now, short_retry, json.dumps(result, ensure_ascii=False)))
        return result


def export_tsv(db, course):
    """Export Anki-compatible UTF-8 text, with quoted multiline/tab fields."""
    stream = io.StringIO(newline="")
    stream.write("#separator:tab\n#html:false\n#columns:" + "\t".join(_COLUMNS) + "\n")
    writer = csv.writer(stream, delimiter="\t", quoting=csv.QUOTE_ALL)
    for front, back, concept, source, page, draft in db.execute("""
        SELECT front,back,concept,source,page,draft FROM cards WHERE course=? ORDER BY id
    """, (course,)):
        writer.writerow((front, back, concept, source, page, draft))
    return stream.getvalue()


def import_tsv(db, course, text):
    """Import plain two-column Anki TSV or StudyLoop TSV and return rows read."""
    _text(course, "course")
    _text(text, "TSV", required=False)
    stream = io.StringIO(text.removeprefix("\ufeff"), newline="")
    metadata = False
    special = set()
    while True:
        start = stream.tell()
        line = stream.readline()
        if not line.startswith("#"):
            stream.seek(start)
            break
        key, _, value = line[1:].partition(":")
        if key == "columns":
            metadata = tuple(value.strip().split("\t")) == _COLUMNS
        elif key in ("notetype column", "deck column", "tags column", "guid column"):
            index = int(value)
            if index < 1:
                raise ValueError("Invalid Anki column index")
            special.add(index - 1)
    count = 0
    try:
        with _atomic(db):
            for fields in csv.reader(stream, delimiter="\t", strict=True):
                if not fields:
                    continue
                if special and not metadata:
                    fields = [field for index, field in enumerate(fields) if index not in special]
                if len(fields) < 2 or (metadata and len(fields) != len(_COLUMNS)):
                    raise ValueError("Invalid TSV row")
                front, back = fields[:2]
                concept, source, page, draft = fields[2:] if metadata else (front, "", "", "0")
                for name, value in (("concept", concept), ("front", front), ("back", back)):
                    _text(value, name)
                if draft not in ("0", "1"):
                    raise ValueError("Invalid draft flag")
                _upsert(db, course, concept, front, back, source, _page(int(page) if page else None),
                        None, draft == "1")
                count += 1
    except csv.Error as error:
        raise ValueError("Invalid TSV format") from error
    return count
