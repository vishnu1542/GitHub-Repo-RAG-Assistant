"""Thread transcripts and extracted notes live outside the public code index."""

import json
import os
import re
from uuid import uuid4

from fastapi import HTTPException

from app.memory_db import database


def words(text):
    return set(re.findall(r"\w{3,}", text.lower())) - {
        "the",
        "how",
        "where",
        "what",
        "and",
        "this",
        "that",
        "does",
        "from",
        "can",
        "for",
    }


def extract(question, answer, sources):
    if re.search(
        r"\b(i prefer|please always|always explain|my preference)\b",
        question,
        re.IGNORECASE,
    ):
        yield "preference", question[:300]
    elif re.search(
        r"\b(we decided|we chose|already tried|remember that|we tried)\b",
        question,
        re.IGNORECASE,
    ):
        yield "decision", question[:400]
    elif sources and re.search(
        r"\b(architecture|design|flow|authentication|debug|bug|error|fix|solution|implemented)\b",
        question,
        re.IGNORECASE,
    ):
        yield (
            "technical",
            f"{question[:120]} — {answer[:250]} ({sources[0]['file_path']})",
        )


class Memory:
    def __init__(self, owner, project):
        if not project.strip():
            raise HTTPException(422, "Select a repository first.")
        self.scope = (owner, project)
        self.window = max(1, int(os.getenv("RECENT_TURNS", "4")))

    def create(self):
        tid = str(uuid4())
        with database() as db:
            db.execute(
                "INSERT INTO threads(id,owner,project) VALUES(?,?,?)",
                (tid, *self.scope),
            )
        return tid

    def threads(self):
        with database() as db:
            tie_breaker = "id" if db.postgres else "rowid"
            return [
                dict(r)
                for r in db.execute(
                    f"SELECT id AS thread_id,title,updated FROM threads WHERE owner=? AND project=? ORDER BY updated DESC,{tie_breaker} DESC",
                    self.scope,
                )
            ]

    def check(self, db, tid, *, lock=False):
        suffix = " FOR UPDATE" if lock and db.postgres else ""
        row = db.execute(
            "SELECT * FROM threads WHERE owner=? AND project=? AND id=?" + suffix,
            (*self.scope, tid),
        ).fetchone()
        if not row:
            raise HTTPException(
                404,
                "Conversation unavailable. Select the correct repository and conversation.",
            )
        return row

    def history(self, tid):
        with database() as db:
            thread = self.check(db, tid)
            rows = db.execute("SELECT * FROM turns WHERE thread=? ORDER BY seq", (tid,))
            return {
                "thread_id": tid,
                "project_id": self.scope[1],
                "summary": thread["summary"],
                "turns": [
                    {**row, "sources": json.loads(row["sources"])} for row in rows
                ],
            }

    def clear(self, tid, delete=False):
        with database(write=True) as db:
            self.check(db, tid, lock=True)
            if delete:
                db.execute("DELETE FROM threads WHERE id=?", (tid,))
            else:
                db.execute("DELETE FROM turns WHERE thread=?", (tid,))
                db.execute("DELETE FROM notes WHERE thread=?", (tid,))
                db.execute(
                    "UPDATE threads SET summary='',title='New conversation' WHERE id=?",
                    (tid,),
                )

    def notes(self, query="", sha=None):
        with database() as db:
            return self._notes(db, query, sha)

    def _notes(self, db, query, sha):
        sql = """SELECT n.* FROM notes n JOIN threads t ON t.id=n.thread
                 WHERE t.owner=? AND t.project=?"""
        args = self.scope
        if sha:
            sql += " AND (n.sha=? OR n.kind='preference')"
            args = (*args, sha)
        sql += " ORDER BY n.updated DESC,n.id DESC"
        notes = [dict(r) for r in db.execute(sql, args)]
        if not query:
            return notes
        terms = words(query)

        def score(n):
            return len(terms & words(n["content"])) + (n["kind"] == "preference")

        return sorted(filter(score, notes), key=score, reverse=True)[:4]

    def edit(self, nid, content=None):
        with database() as db:
            where = " WHERE id=? AND thread IN (SELECT id FROM threads WHERE owner=? AND project=?)"
            args = (nid, *self.scope)
            if content is None:
                result = db.execute("DELETE FROM notes" + where, args)
            else:
                result = db.execute(
                    "UPDATE notes SET content=?,updated=CURRENT_TIMESTAMP" + where,
                    (content, *args),
                )
            if not result.rowcount:
                raise HTTPException(404, "Memory unavailable.")

    def context(self, tid, query, sha):
        rows = []
        with database() as db:
            if tid is not None:
                thread = self.check(db, tid)
                rows = db.execute(
                    "SELECT * FROM turns WHERE thread=? AND sha=? ORDER BY seq DESC LIMIT ?",
                    (tid, sha, self.window),
                ).fetchall()
            search = query
            if rows and (
                len(query.split()) < 7
                or re.search(
                    r"\b(it|that|those|this|they|there|its)\b", query, re.IGNORECASE
                )
            ):
                last = rows[0]
                search = f"{query}\nPrevious topic: {last['question'][:200]} {last['answer'][:150]}"
            notes = self._notes(db, search, sha)
        recent = [f"Q: {r['question'][:220]} A: {r['answer'][:450]}" for r in rows]
        parts = recent[:1] + [n["content"] for n in notes]
        if rows:
            parts.append(thread["summary"])
            parts.extend(recent[1:])
        # UTF-8 byte budget conservatively bounds token usage without a remote tokenizer.
        limit = max(0, int(os.getenv("MEMORY_BUDGET", "3000")))
        return search, "\n".join(parts).encode()[:limit].decode(errors="ignore")

    def save(self, tid, question, answer, sources, sha):
        with database(write=True) as db:
            thread = self.check(db, tid, lock=True)
            prev = db.execute(
                "SELECT sha FROM turns WHERE thread=? ORDER BY seq DESC LIMIT 1", (tid,)
            ).fetchone()
            summary = thread["summary"] if prev and prev["sha"] == sha else ""
            old = db.execute(
                "SELECT * FROM turns WHERE thread=? AND sha=? ORDER BY seq DESC LIMIT 1 OFFSET ?",
                (tid, sha, self.window - 1),
            ).fetchone()
            if old:
                summary = (
                    summary + f"\n{old['question'][:80]} → {old['answer'][:140]}"
                )[-900:]
            db.execute(
                "INSERT INTO turns(thread,question,answer,sources,sha) VALUES(?,?,?,?,?)",
                (tid, question, answer, json.dumps(sources), sha),
            )
            db.execute(
                "UPDATE threads SET title=?,summary=?,updated=CURRENT_TIMESTAMP WHERE id=?",
                (thread["title"] if prev else question[:70], summary, tid),
            )
            for kind, content in extract(question, answer, sources):
                db.execute(
                    """INSERT INTO notes(id,thread,kind,content,sha) VALUES(?,?,?,?,?)
                    ON CONFLICT(thread,kind,content) DO UPDATE SET sha=excluded.sha,updated=CURRENT_TIMESTAMP""",
                    (str(uuid4()), tid, kind, content, sha),
                )
