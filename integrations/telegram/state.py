"""Durable Telegram queues and explicitly approved report deliveries."""

import json
import sqlite3
import time


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA journal_mode = WAL;
            PRAGMA synchronous = FULL;
            CREATE TABLE IF NOT EXISTS jobs (
                number INTEGER PRIMARY KEY,
                prompt TEXT UNIQUE NOT NULL,
                route TEXT NOT NULL,
                session TEXT NOT NULL,
                message TEXT NOT NULL,
                created INTEGER NOT NULL,
                submitted INTEGER NOT NULL DEFAULT 0,
                completed INTEGER NOT NULL DEFAULT 0,
                sent INTEGER NOT NULL DEFAULT 0,
                form TEXT
            );
            CREATE INDEX IF NOT EXISTS jobs_route ON jobs(route, completed, number);
            CREATE INDEX IF NOT EXISTS jobs_session ON jobs(session, completed, number);
            CREATE TABLE IF NOT EXISTS destinations (
                route TEXT PRIMARY KEY, title TEXT NOT NULL, chat INTEGER NOT NULL, topic INTEGER
            );
            CREATE TABLE IF NOT EXISTS reports (
                prompt TEXT PRIMARY KEY, session TEXT NOT NULL, route TEXT NOT NULL,
                status TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS destination_access (
                user INTEGER NOT NULL,
                route TEXT NOT NULL REFERENCES destinations(route),
                PRIMARY KEY (user, route)
            );
        """)

    def enqueue(self, prompt, route, session, message, *, submitted=False, sent=0, completed=False):
        with self.db:
            row = self.db.execute(
                """INSERT OR IGNORE INTO jobs(prompt,route,session,message,created,submitted,sent,completed)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (prompt, route, session, json.dumps(message), int(time.time()), submitted, sent, completed),
            )
        return row.rowcount == 1

    def job(self, prompt):
        return self.db.execute("SELECT * FROM jobs WHERE prompt=?", (prompt,)).fetchone()

    def session_heads(self):
        return self.db.execute("""
            SELECT * FROM jobs WHERE number IN (
                SELECT MIN(number) FROM jobs WHERE completed=0 GROUP BY session
            ) ORDER BY number
        """).fetchall()

    def following_job(self, job):
        return self.db.execute(
            "SELECT * FROM jobs WHERE session=? AND completed=0 AND number>? ORDER BY number LIMIT 1",
            (job["session"], job["number"]),
        ).fetchone()

    def update(self, prompt, *, submitted=None, completed=None, sent=None, form=...):
        changes = {}
        for key, value in (("submitted", submitted), ("completed", completed), ("sent", sent)):
            if value is not None:
                changes[key] = value
        if form is not ...:
            changes["form"] = json.dumps(form) if form is not None else None
        if changes:
            with self.db:
                self.db.execute("UPDATE jobs SET " + ",".join(f"{key}=?" for key in changes) + " WHERE prompt=?",
                                (*changes.values(), prompt))

    def question(self, chat, card):
        for row in self.db.execute("SELECT * FROM jobs WHERE completed=0 AND form IS NOT NULL"):
            message, form = json.loads(row["message"]), json.loads(row["form"])
            if message["chat"]["id"] == chat and form.get("card") == card:
                return row, message, form
        return None

    def observe(self, route, title, chat, topic, user):
        with self.db:
            self.db.execute("""INSERT INTO destinations(route,title,chat,topic) VALUES (?,?,?,?)
                            ON CONFLICT(route) DO UPDATE SET title=excluded.title""", (route, title, chat, topic))
            self.db.execute("INSERT OR IGNORE INTO destination_access(user,route) VALUES (?,?)", (user, route))

    def destinations(self, user):
        return [dict(row) for row in self.db.execute("""
            SELECT destinations.* FROM destinations JOIN destination_access USING (route)
            WHERE user=? ORDER BY title, route
        """, (user,))]

    def report(self, prompt):
        return self.db.execute("SELECT * FROM reports WHERE prompt=?", (prompt,)).fetchone()

    def reserve_report(self, prompt, session, route):
        with self.db:
            result = self.db.execute("INSERT OR IGNORE INTO reports VALUES (?,?,?,'sending')",
                                     (prompt, session, route))
        return bool(result.rowcount)

    def report_status(self, prompt, status):
        with self.db:
            self.db.execute("UPDATE reports SET status=? WHERE prompt=?", (status, prompt))
