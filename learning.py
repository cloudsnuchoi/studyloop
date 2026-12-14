"""Teaching-strategy policy for one learner's Studyloop SQLite database.

Call initialize after creating Studyloop's schema and before BEGIN IMMEDIATE.
Run assign, set_enabled, and observe inside the caller's write transaction.
Call observe only after inserting a real practice row, in the same transaction.
These functions leave commit and rollback to the caller. stats is read-only.

Policy starts enabled with equal strategy probabilities. It uses a softmax of
smoothed success scores and an 18% uniform exploration mix. Each strategy
starts with a Beta(2, 2) prior and can borrow at most one effective observation
from the learner's other courses. Other courses contribute aggregate scores
only. The Korean instructions work with either text or visual explanations.

Correct, hint, and wrong count as 1, 0.25, and 0 success respectively. Ordinary
practice gets 0.35 evidence, transfer 0.65, and a review at least 24 hours after
the preceding same-concept attempt and past its due time gets 1. An early review
gets ordinary practice evidence. Each observation measures the strategy used for
that response. A later review adds its own evidence without changing old rows.
"""

import math
import random
import uuid


_INSTRUCTIONS = {
    "recall": "핵심 개념을 보지 않고 자기 말로 떠올리게 한 뒤 짧게 확인하세요.",
    "contrast": "헷갈리는 두 사례를 비교하고 어떤 차이가 결론을 바꾸는지 물어보세요.",
    "worked": "예제 하나의 풀이를 보여 주고 비슷한 문제의 다음 단계 하나를 직접 풀게 하세요.",
}
_REWARDS = dict(correct=1.0, hint=0.25, wrong=0.0)
_EXPLORATION = 0.18


def initialize(db):
    """Create policy tables idempotently, without importing legacy practice."""
    db.executescript("""
        CREATE TABLE IF NOT EXISTS delivery(
            id INTEGER PRIMARY KEY, assigned TEXT, support TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS learning_courses(
            course TEXT PRIMARY KEY, enabled INTEGER NOT NULL, revision INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS learning_pending(
            sid TEXT NOT NULL, course TEXT NOT NULL, id TEXT NOT NULL UNIQUE,
            strategy TEXT NOT NULL, probability REAL NOT NULL, explore INTEGER NOT NULL,
            after_id INTEGER NOT NULL, PRIMARY KEY(sid, course));
        CREATE TABLE IF NOT EXISTS learning_history(
            id INTEGER PRIMARY KEY, course TEXT NOT NULL, concept TEXT NOT NULL,
            strategy TEXT NOT NULL, outcome TEXT NOT NULL, kind TEXT NOT NULL,
            ts INTEGER NOT NULL, before REAL NOT NULL, after REAL NOT NULL,
            probability REAL, evidence REAL NOT NULL, success REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS learning_history_course
            ON learning_history(course, ts DESC, id DESC);
    """)


def _course_state(db, course):
    row = db.execute(
        "SELECT enabled, revision FROM learning_courses WHERE course=?", (course,)
    ).fetchone()
    return (bool(row["enabled"]), row["revision"]) if row else (True, 0)


def _scores(db, course):
    scores = {strategy: dict(alpha=2.0, beta=2.0, n=0) for strategy in _INSTRUCTIONS}
    for row in db.execute("""
        SELECT strategy, course = ? AS local, count(*) AS n,
               sum(evidence) AS evidence, sum(success) AS success
        FROM learning_history WHERE evidence > 0 GROUP BY strategy, local
    """, (course,)):
        score = scores[row["strategy"]]
        evidence, success = row["evidence"], row["success"]
        if row["local"]:
            score["n"] = row["n"]
        else:
            fraction = min(0.15, 1.0 / evidence)
            evidence *= fraction
            success *= fraction
        score["alpha"] += success
        score["beta"] += evidence - success
    for score in scores.values():
        score["mean"] = score["alpha"] / (score["alpha"] + score["beta"])
    return scores


def _policy(scores, enabled):
    if not enabled:
        fixed = dict(recall=1.0, contrast=0.0, worked=0.0)
        return fixed, fixed
    logits = {strategy: math.exp(score["mean"] / 0.15) for strategy, score in scores.items()}
    total = sum(logits.values())
    exploit = {strategy: value / total for strategy, value in logits.items()}
    weights = {
        strategy: (1 - _EXPLORATION) * probability + _EXPLORATION / len(exploit)
        for strategy, probability in exploit.items()
    }
    return weights, exploit


def context(db, course):
    """Read the effective distribution in the caller's current SQLite snapshot.

    A course revision alone misses updates in other sessions and subjects.
    Keep other-course exercise text out of model context.
    """
    enabled, revision = _course_state(db, course)
    shared = db.execute("SELECT count(*) FROM learning_history WHERE evidence>0").fetchone()[0]
    weights, _ = _policy(_scores(db, course), enabled)
    return dict(shared_revision=shared, weights=weights, course_revision=revision, enabled=enabled)


def stats(db, course):
    """Return selection weights, scores, local policy revision, and course history.

    Score n counts credited local rows. Alpha, beta, and mean include priors and
    pooled evidence, so cross-course activity can move them independently of
    the local revision. History is ordered by practice time and then ID.
    """
    enabled, revision = _course_state(db, course)
    scores = _scores(db, course)
    weights, _ = _policy(scores, enabled)
    history = [dict(row) for row in db.execute("""
        SELECT id, concept, strategy, outcome, kind, ts, before, after, probability
        FROM learning_history WHERE course=? ORDER BY ts DESC, id DESC
    """, (course,))]
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='delivery'").fetchone():
        details = {r[0]:r for r in db.execute("""SELECT d.id,d.assigned,d.support,h.evidence
            FROM delivery d JOIN learning_history h ON h.id=d.id WHERE h.course=?""",(course,))}
        for item in history:
            detail = details.get(item["id"])
            if detail and detail[1] is not None:
                item.update(assigned=detail[1], support=detail[2], credited=bool(detail[3]))
    shared = db.execute("SELECT count(*) FROM learning_history WHERE evidence>0").fetchone()[0]
    return dict(weights=weights, scores=scores, revision=revision, enabled=enabled,
                shared_revision=shared, history=history)


def set_enabled(db, course, enabled):
    """Toggle adaptation for a course and retire pending prompts on transitions.

    Disabled courses use fixed recall and log outcomes without updating scores.
    Re-enabling resumes from previously credited evidence.
    """
    enabled = bool(enabled)
    if _course_state(db, course)[0] == enabled:
        return
    db.execute("""
        INSERT INTO learning_courses VALUES(?,?,1)
        ON CONFLICT(course) DO UPDATE SET enabled=excluded.enabled, revision=revision+1
    """, (course, enabled))
    db.execute("DELETE FROM learning_pending WHERE course=?", (course,))


def _pending(db, sid, course):
    return db.execute(
        "SELECT * FROM learning_pending WHERE sid=? AND course=?", (sid, course)
    ).fetchone()


def assign(db, sid, course):
    """Persist one pending prompt per session and course. Repeat calls reuse it.

    Probability is the full marginal selection probability, including both
    exploration and exploitation. Only a later practice ID can consume it.
    """
    row = _pending(db, sid, course)
    if row is None:
        enabled, _ = _course_state(db, course)
        weights, exploit = _policy(_scores(db, course), enabled)
        explore = enabled and random.random() < _EXPLORATION
        strategy = (random.choices(tuple(exploit), weights=None if explore else tuple(exploit.values()))[0]
                    if enabled else "recall")
        db.execute("""
            INSERT INTO learning_pending(sid, course, id, strategy, probability, explore, after_id)
            VALUES(?,?,?,?,?,?,(SELECT coalesce(max(id), 0) FROM practice))
        """, (sid, course, uuid.uuid4().hex, strategy, weights[strategy], explore))
        row = _pending(db, sid, course)
    return dict(id=row["id"], strategy=row["strategy"], probability=row["probability"],
                instruction=_INSTRUCTIONS[row["strategy"]], explore=bool(row["explore"]))


def _evidence(db, practice, kind):
    if kind == "transfer":
        return 0.65
    if kind == "review":
        previous = db.execute("""
            SELECT ts, due FROM practice WHERE course=? AND concept=? AND id<?
            ORDER BY id DESC LIMIT 1
        """, (practice["course"], practice["concept"], practice["id"])).fetchone()
        if previous and practice["ts"] >= max(previous["due"], previous["ts"] + 86400):
            return 1.0
    return 0.35


def observe(db, practice_id, strategy=None, kind="practice", assignment=None, *, support="none"):
    """Log a practice row once and consume a matching pending prompt, if any.

    Pass an assignment ID or the dictionary returned by assign to require a
    particular prompt. A stale or mismatched ID never consumes a newer prompt.
    An explicit strategy takes precedence. An override that changes the strategy
    has no logged propensity. Unattributed rows log as unknown with zero
    weights and no evidence. Missing practice IDs are errors. Replays are no-ops.
    """
    if db.execute("SELECT 1 FROM learning_history WHERE id=?", (practice_id,)).fetchone():
        return
    if strategy is not None and strategy not in _INSTRUCTIONS:
        raise ValueError("Unknown teaching strategy")
    if kind not in ("practice", "transfer", "review"):
        raise ValueError("Unknown observation kind")
    practice = db.execute("SELECT * FROM practice WHERE id=?", (practice_id,)).fetchone()
    if practice is None or practice["outcome"] not in _REWARDS:
        raise ValueError("A graded practice record is required")

    assigned = None
    sid, course = practice["sid"], practice["course"]
    row = _pending(db, sid, course)
    assignment_id = assignment["id"] if isinstance(assignment, dict) else assignment
    probability = None
    if row and practice_id > row["after_id"] and (assignment is None or assignment_id == row["id"]):
        if assignment_id is not None:
            assigned = row["strategy"]
        if assignment_id is not None and strategy == row["strategy"]:
            probability = row["probability"]
        db.execute("DELETE FROM learning_pending WHERE id=?", (row["id"],))

    enabled, _ = _course_state(db, course)
    # Allocation proves which question was pending, never how it was taught.
    db.execute("INSERT INTO delivery VALUES(?,?,?)", (practice_id, assigned, support))
    eligible = enabled and strategy and support in ("none", "hint")
    evidence = _evidence(db, practice, kind) if eligible else 0.0
    before = _policy(_scores(db, course), enabled)[0][strategy] if strategy else 0.0
    outcome = practice["outcome"]
    db.execute("""
        INSERT INTO learning_history VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
    """, (practice_id, course, practice["concept"], strategy or "unknown", outcome,
          kind, practice["ts"], before, before, probability, evidence, evidence * _REWARDS[outcome]))
    if evidence:
        after = _policy(_scores(db, course), enabled)[0][strategy]
        db.execute("UPDATE learning_history SET after=? WHERE id=?", (after, practice_id))
        db.execute("""
            INSERT INTO learning_courses VALUES(?,1,1)
            ON CONFLICT(course) DO UPDATE SET revision=revision+1
        """, (course,))
