"""Local accounts, revocable sessions and per-user access to the media library."""
from collections import OrderedDict
from branding import GAME_NAME
import contextlib
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import threading
import time

ROOT=Path(__file__).resolve().parent/".data"
LIFETIME=30*24*3600
HASHERS=threading.BoundedSemaphore(2)
ATTEMPTS=OrderedDict()
SESSION_LIMIT=8
LIMIT=threading.Lock()


class AccountError(Exception):
    def __init__(self,message,status=400):
        super().__init__(message)
        self.status=status


@contextlib.contextmanager
def database():
    with contextlib.closing(sqlite3.connect(ROOT/"accounts.sqlite3",timeout=10)) as db:
        db.row_factory=sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        with db:
            yield db


def initialize():
    ROOT.mkdir(mode=0o700 if os.name!="nt" else 0o777,exist_ok=True)
    if os.name=="posix":
        ROOT.chmod(0o700)
        file=ROOT/"accounts.sqlite3"
        if not file.exists():
            file.touch(mode=0o600,exist_ok=True)
        file.chmod(0o600)
    with database() as db:
        db.executescript("""
          CREATE TABLE IF NOT EXISTS users(
            id INTEGER PRIMARY KEY, name TEXT UNIQUE COLLATE NOCASE, salt BLOB, digest BLOB
          );
          CREATE TABLE IF NOT EXISTS display_names(
            user INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
            name TEXT NOT NULL CHECK(length(name) BETWEEN 1 AND 24)
          );
          CREATE TABLE IF NOT EXISTS sessions(
            digest BLOB PRIMARY KEY, user INTEGER REFERENCES users(id), expires REAL
          );
          CREATE INDEX IF NOT EXISTS sessions_user ON sessions(user,expires);
          CREATE INDEX IF NOT EXISTS sessions_expires ON sessions(expires);
          CREATE TABLE IF NOT EXISTS media(
            id TEXT PRIMARY KEY, kind TEXT, title TEXT, role TEXT, words TEXT,
            start REAL, duration REAL, created REAL, round_id TEXT, credits TEXT
          );
          CREATE TABLE IF NOT EXISTS library(
            user INTEGER REFERENCES users(id), media TEXT REFERENCES media(id),
            PRIMARY KEY(user,media)
          );
        """)


def fingerprint(value):
    return hashlib.sha256(value.encode()).digest()


def current(cookie):
    if not cookie:
        return None
    with database() as db:
        row=db.execute("""SELECT u.id,u.name FROM users u JOIN sessions s ON u.id=s.user
                          WHERE s.digest=? AND s.expires>?""",(fingerprint(cookie),time.time())).fetchone()
    return dict(row) if row else None


def is_admin(user):
    # Only use the canonical account returned by current() or login().
    return bool(user and user["name"]=="karyeet")


def display_name(uid,name=None,initial=False):
    with database() as db:
        if name is not None:
            # Concurrent first visits must agree on one generated name.
            if initial:
                db.execute("INSERT OR IGNORE INTO display_names(user,name) VALUES(?,?)",(uid,name))
            else:
                db.execute("""INSERT INTO display_names(user,name) VALUES(?,?)
                              ON CONFLICT(user) DO UPDATE SET name=excluded.name""",(uid,name))
        row=db.execute("SELECT name FROM display_names WHERE user=?",(uid,)).fetchone()
    return row["name"] if row else None


def logout(cookie):
    with database() as db:
        db.execute("DELETE FROM sessions WHERE digest=? OR expires<=?",(fingerprint(cookie),time.time()))


def throttle(*buckets):
    """Sliding minute windows. Bound memory even for arbitrary account names."""
    with LIMIT:
        now=time.monotonic()
        cutoff=now-60
        while ATTEMPTS and next(iter(ATTEMPTS.values()))[-1]<=cutoff:
            ATTEMPTS.popitem(last=False)
        for key,limit in buckets:
            recent=[t for t in ATTEMPTS.get(key,()) if t>cutoff]
            if len(recent)>=limit:
                raise AccountError("Too many attempts. Try again in a minute.",429)
            ATTEMPTS[key]=recent+[now]
            ATTEMPTS.move_to_end(key)
        while len(ATTEMPTS)>8192:
            ATTEMPTS.popitem(last=False)


def predictable(password,name):
    # Local, whole-value checks only. No password or hash is sent to a third party.
    value=password.casefold().strip()
    common=("password","password1","1234567890","0123456789","qwertyuiop",
            "qwerty","abc123","letmein","iloveyou","changeme","welcome",
            "administrator",GAME_NAME.casefold(),"duboff","dub-off","dub off",name.casefold())
    if value in {"correct horse battery staple","correcthorsebatterystaple",
                 "qwertyuiopasdfghjkl","qwertyuiopasdfghjklzxcvbnm","abcdefghijklmnopqrstuvwxyz"}:
        return True
    if len(value)<=1 or (len(set(value))<=3 and value in (value+value)[1:-1]):
        return True
    return any(value==(word*(len(value)//len(word)+1))[:len(value)] or
               value in (word+"123456789",word+"1234567890",word+"123456!",word+"!","my"+word+"123456")
               for word in common)


def login(data,register,address,previous=""):
    name,password=data.get("username"),data.get("password")
    if not isinstance(name,str) or not re.fullmatch(r"[a-zA-Z0-9_-]{3,24}",name):
        raise AccountError("Use 3\u201324 letters, numbers, underscores or hyphens for your username.")
    # A fresh installation must never grant admin to the first person to sign up.
    if register and name.casefold()=="karyeet":
        raise AccountError("That username is unavailable.",409)
    minimum=8
    if not isinstance(password,str) or not minimum<=len(password)<=256:
        raise AccountError(f"Use a password between {minimum} and 256 characters.")
    if register and predictable(password,name):
        raise AccountError("That password is too easy to guess. Choose a unique passphrase.")
    try:
        raw=password.encode("utf-8")
    except UnicodeError:
        raise AccountError("Invalid password encoding.") from None
    bucket=("register" if register else "login",name.casefold())
    throttle((("auth",address),12),(bucket,10))
    if not HASHERS.acquire(timeout=1):
        raise AccountError("Sign-in is busy. Try again shortly.",429)
    try:
        with database() as db:
            row=db.execute("SELECT id,name,salt,digest FROM users WHERE name=?",(name,)).fetchone()
        # Do the same expensive work for unknown users and duplicate registrations.
        salt=secrets.token_bytes(16) if register or not row else row["salt"]
        digest=hashlib.scrypt(raw,salt=salt,n=2**17,r=8,p=1,maxmem=256*1024**2,dklen=64)
    finally:
        HASHERS.release()
    with database() as db:
        if register:
            try:
                uid=db.execute("INSERT INTO users(name,salt,digest) VALUES(?,?,?)",(name,salt,digest)).lastrowid
            except sqlite3.IntegrityError:
                raise AccountError("That username is already in use.",409)
        else:
            if not row or not hmac.compare_digest(row["digest"],digest):
                raise AccountError("Incorrect username or password.",401)
            uid,name=row["id"],row["name"]
        value=secrets.token_urlsafe(32)
        now=time.time()
        db.execute("DELETE FROM sessions WHERE expires<=? OR digest=?",(now,fingerprint(previous)))
        db.execute("INSERT INTO sessions VALUES(?,?,?)",(fingerprint(value),uid,now+LIFETIME))
        db.execute("""DELETE FROM sessions WHERE rowid IN
                      (SELECT rowid FROM sessions WHERE user=? ORDER BY expires DESC,rowid DESC
                       LIMIT -1 OFFSET ?)""",(uid,SESSION_LIMIT))
    with LIMIT:
        ATTEMPTS.pop(bucket,None)
    return {"id":uid,"name":name},value


def save(path,owners,clip,round_id,role="",line=None,credits=None):
    owners=set(owners)-{None}
    # Guest-only premieres belong to the server archive, with no personal
    # library entry. Individual guest voice tracks remain temporary.
    if not owners and line is not None:
        return
    line=line or {}
    item=secrets.token_urlsafe(24)+path.suffix
    dest=ROOT/item
    try:
        # Separate directory entries let the live round and the library expire independently.
        try:
            os.link(path,dest)
        except OSError:
            shutil.copyfile(path,dest)
        with database() as db:
            db.execute("INSERT INTO media VALUES(?,?,?,?,?,?,?,?,?,?)",
                       (item,"take" if line else "video",clip["name"],role,line.get("text",""),
                        line.get("start",0),line["end"]-line["start"] if line else clip["duration"],time.time(),
                        round_id,json.dumps(credits or [])))
            db.executemany("INSERT INTO library VALUES(?,?)",[(user,item) for user in owners])
    except Exception:
        dest.unlink(missing_ok=True)
        raise


def library(user):
    with database() as db:
        return [dict(row,credits=json.loads(row["credits"])) for row in db.execute(
            """SELECT m.* FROM library l JOIN media m ON l.media=m.id
               WHERE l.user=? ORDER BY m.created DESC""",(user,))]


def admin_library(user,query,kind,page):
    if not is_admin(user):
        raise AccountError("Access denied.",403)
    if (not isinstance(query,str) or len(query)>160 or kind not in ("all","take","video")
            or type(page) is not int or not 0<=page<=1000000):
        raise AccountError("Invalid library filter.")
    size=30
    with database() as db:
        rows=db.execute("""
            SELECT m.*,coalesce(group_concat(u.name, ', '),'Guest-only round') AS owners FROM media m
            LEFT JOIN library l ON l.media=m.id LEFT JOIN users u ON u.id=l.user
            WHERE (?='all' OR m.kind=?)
            GROUP BY m.id
            HAVING ?='' OR instr(lower(m.title||' '||m.role||' '||m.words||' '||m.credits||' '||owners),lower(?))>0
            ORDER BY m.created DESC,m.id LIMIT ? OFFSET ?
        """,(kind,kind,query,query,size+1,page*size)).fetchall()
    return dict(items=[dict(row,credits=json.loads(row["credits"])) for row in rows[:size]],
                more=len(rows)>size)


def valid_media_id(item):
    # save() generates a 24-byte random ID and an encoder-selected suffix.
    return isinstance(item,str) and re.fullmatch(r"[A-Za-z0-9_-]{32}\.(?:wav|mp4)",item)


def admin_lookup(user,item):
    if not is_admin(user) or not valid_media_id(item):
        return None
    with database() as db:
        row=db.execute("SELECT id FROM media WHERE id=?",(item,)).fetchone()
    return ROOT/row[0] if row else None


def lookup(user,item):
    if not valid_media_id(item):
        return None
    with database() as db:
        row=db.execute("SELECT media FROM library WHERE user=? AND media=?",(user,item)).fetchone()
    return ROOT/row[0] if row else None


def remove(user,item):
    if not valid_media_id(item):
        raise AccountError("Recording not found.",404)
    with database() as db:
        if not db.execute("DELETE FROM library WHERE user=? AND media=?",(user,item)).rowcount:
            raise AccountError("Recording not found.",404)
        if not db.execute("SELECT 1 FROM library WHERE media=?",(item,)).fetchone():
            db.execute("DELETE FROM media WHERE id=?",(item,))
            try:
                (ROOT/item).unlink(missing_ok=True)
            except PermissionError:
                raise AccountError("Close the media player and try deleting again.",409)
