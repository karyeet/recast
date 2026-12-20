"""Public Dub-Off scenes. Credits are checked before fetching any media."""
import argparse
import contextlib
import json
import os
from pathlib import Path
import re
import shutil
import threading
import time
from urllib.parse import urlencode, unquote
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.error import HTTPError, URLError
from functools import lru_cache

from catalog import ImportProblem, require, MAX_PACK, USER_AGENT
import packs

ROOT=Path(__file__).resolve().parent/".data"/"scenes"
SITE="https://app.dub-off.com"
SOURCE="duboff"
SLUG=r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,139}"
LIMIT=200_000_000_000
LOCK=threading.Lock()


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args):
        return None


def get(path):
    req=Request(SITE+path,headers={"User-Agent":USER_AGENT})
    return build_opener(NoRedirect).open(req,timeout=40)


def read_json(path):
    with get(path) as r:
        raw=r.read(16*1024**2+1)
        require(len(raw)<=16*1024**2,"Scene listing too large.")
        return json.loads(raw)


def eligible(row):
    if not isinstance(row,dict) or not re.fullmatch(SLUG,str(row.get("id") or "")):
        return False
    # Built-ins sometimes only have an attribution, with no clickable source.
    credits=json.dumps([row.get(k) for k in ("sourcePack","sourceUrl","source","url","tagline")],ensure_ascii=False)
    return not re.search(r"choicer[\s_-]*voicer|game[\s_-]*banana|voicerpacks\.com",unquote(credits),re.I)


def atomic_json(path,value):
    data=json.dumps(value,ensure_ascii=False,separators=(",",":"))
    tmp=path.with_suffix(".tmp")
    tmp.write_text(data,encoding="utf8")
    tmp.replace(path)


def refresh():
    ROOT.mkdir(parents=True,exist_ok=True,mode=0o700)
    rows={}
    excluded=set()
    url="/scenes/library.json"
    cursors=set()
    while url:
        page=read_json(url)
        builtin=isinstance(page,list)
        batch=page if builtin else page["scenes"]
        for row in batch:
            key=row.get("id")
            if not eligible(row):
                excluded.add(key)
                rows.pop(key,None)
            elif key not in excluded:
                rows[key]=row
        print("Index",len(rows),"eligible,",len(excluded),"excluded",flush=True)
        if builtin:
            url="/api/community/scenes"
        else:
            cursor=page.get("next")
            if not cursor:
                break
            require(isinstance(cursor,str) and len(cursor)<=512 and cursor not in cursors,"Invalid scene cursor.")
            cursors.add(cursor)
            url="/api/community/scenes?"+urlencode({"cursor":cursor})
        time.sleep(.5)
    require(rows,"No eligible scenes found.")
    atomic_json(ROOT/"index.json",rows)
    return rows

@contextlib.contextmanager
def writer():
    ROOT.mkdir(parents=True,exist_ok=True,mode=0o700)
    with LOCK,(ROOT/".lock").open("a") as lock:
        if os.name=="posix":
            import fcntl
            fcntl.flock(lock,fcntl.LOCK_EX)
        yield


def usage():
    return sum(p.stat().st_size for p in ROOT.rglob("*") if p.is_file())


def asset(key,name,path,budget):
    if path.is_file():
        return
    require(re.fullmatch(SLUG,key) and re.fullmatch(r"(?:v[0-9]+/)?[A-Za-z0-9_-]+\.(mp4|m4a|jpg)",name),
            "Invalid scene asset.")
    part=path.with_suffix(".partial")
    part.unlink(missing_ok=True)
    maximum=min(MAX_PACK,budget[0],shutil.disk_usage(ROOT).free-1024**3)
    if path.suffix==".jpg":
        maximum=min(maximum,8*1024**2)
    try:
        with get("/scenes/"+key+"/"+name) as response,part.open("xb") as out:
            size=int(response.headers.get("Content-Length") or 0)
            require(size<=maximum,"Scene storage or file limit reached.")
            while block:=response.read(1024**2):
                require(out.tell()+len(block)<=maximum,"Scene storage or file limit reached.")
                if not out.tell():
                    packs.signature(path.suffix,block[:4096])
                out.write(block)
            require(out.tell()>0 and (not size or size==out.tell()),"Incomplete scene asset.")
            written=out.tell()
        part.replace(path)
        budget[0]-=written
    finally:
        part.unlink(missing_ok=True)
        time.sleep(.25)


def cached(key):
    return ROOT/"packs"/key


def ensure(row):
    require(eligible(row),"This scene is credited to an external pack.")
    key=row["id"]
    dest=cached(key)
    if dest.is_dir():
        return dest
    with writer():
        if dest.is_dir():
            return dest
        stage=ROOT/"pending"/key
        stage.mkdir(mode=0o700,parents=True,exist_ok=True)
        dest.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        # Keep room for the index, manifests and progress reports inside the decimal 200 GB limit.
        budget=[LIMIT-usage()-32*1024**2]
        require(budget[0]>0,"Scene storage limit reached.")
        def save(name,local=None):
            asset(key,name,stage/(local or name),budget)
        prefix=row.get("clipDir")
        require(not prefix or re.fullmatch("v[0-9]+",prefix),"Unsupported scene layout.")
        if prefix:
            save(prefix+"/clip.mp4","clip.mp4")
        elif row.get("community"):
            save("clip.mp4")
        else:
            try:
                save("clip-720.mp4","clip.mp4")
            except HTTPError as exc:
                if exc.code!=404:
                    raise
                save("clip.mp4")
        save("original.m4a")
        doc=dict(row,video="clip.mp4",original_audio="original.m4a",duration_ms=row["durationMs"])
        if row.get("hasBackground"):
            save("background.m4a")
            doc["backing_audio"]="background.m4a"
        if row.get("hasVocals"):
            save("vocals.m4a")
        doc["characters"]=[]
        for char in row["characters"]:
            character=dict(char)
            if char.get("hasPortrait") and re.fullmatch(SLUG,char["id"]):
                name="char-"+char["id"]+".jpg"
                try:
                    save(name)
                    character["portrait"]=name
                except HTTPError as exc:
                    if exc.code!=404:
                        raise
            doc["characters"].append(character)
        require(all(packs.duration(p)>0 for p in [stage/"clip.mp4",*stage.glob("*.m4a")]),
                "Scene contains invalid media.")
        atomic_json(stage/"clip.json",doc)
        stage.rename(dest)
        return dest


def sync(rows):
    failures={}
    count=0
    for key,row in rows.items():
        try:
            ensure(row)
            count+=1
            print("Cached",count,"of",len(rows),key,flush=True)
        except Exception as exc:
            failures[key]=str(exc)[:200]
            print("Skipped",key,failures[key],flush=True)
            if "storage limit" in str(exc) or getattr(exc,"code",0)==429:
                break
        atomic_json(ROOT/"progress.json",dict(total=len(rows),completed=count,failures=failures))
    atomic_json(ROOT/"progress.json",dict(total=len(rows),completed=count,failures=failures,finished=True))
    return count==len(rows)





@lru_cache(maxsize=1)
def _load(path,mtime):
    rows=json.loads(path.read_text(encoding="utf8"))
    return {key:row for key,row in rows.items() if eligible(row) and key==row["id"]}


def listing():
    path=ROOT/"index.json"
    if not path.is_file():
        with LOCK:
            if not path.is_file():
                refresh()
    return _load(path,path.stat().st_mtime_ns)


def lookup(key):
    row=listing().get(key)
    require(row,"Scene unavailable or credited to Choicer Voicer or GameBanana.")
    return row


def summary(row):
    key=row["id"]
    secs=round(row["durationMs"]/1000)
    source="Community" if row.get("community") else "Built-in"
    detail=f"{source} / {secs//60}:{secs%60:02}"
    return dict(source=SOURCE,id=key,title=row["title"],detail=detail,cached=cached(key).is_dir(),
                roleCount=len({line["characterId"] for line in row["lines"]}),lineCount=len(row["lines"]),
                url=SITE+"/solo/"+key,preview=SITE+"/scenes/"+key+"/thumb.jpg" if row.get("hasThumb") else "")


def search(query,page):
    words=query.casefold().split()
    results=[]
    for row in listing().values():
        text=" ".join(str(row.get(k) or "") for k in ("title","id","language","mediaTitle","submittedBy","tagline"))
        text+=" "+" ".join(c["name"] for c in row["characters"])
        if all(w in text.casefold() for w in words):
            results.append(row)
    if words:
        results.sort(key=lambda r:query.casefold() not in r["title"].casefold())
    if page is None:
        return [summary(r) for r in results],False
    start=(page-1)*15
    return [summary(r) for r in results[start:start+15]],len(results)>start+15


def info(key):
    row=lookup(key)
    return dict(summary(row),characters=row["characters"],lines=row["lines"],durationMs=row["durationMs"],
                hasBackground=row.get("hasBackground",False),credit=row.get("sourceUrl"))


def download(key):
    row=lookup(key)
    try:
        return row["title"],ensure(row)
    except (OSError,URLError) as exc:
        raise ImportProblem("Could not download this scene. Please try again later.",502) from exc


def status():
    rows=listing()
    return dict(total=len(rows),cached=sum(cached(k).is_dir() for k in rows),limitBytes=LIMIT)

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--resume",action="store_true",help="Use the last saved catalog")
    args=parser.parse_args()
    rows=json.loads((ROOT/"index.json").read_text(encoding="utf8")) if args.resume else refresh()
    raise SystemExit(0 if sync(rows) else 1)
