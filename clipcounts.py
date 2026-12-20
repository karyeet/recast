"""Counts belong to one source and clip. No title matching across catalogs."""
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import threading
import tempfile
import time
import zipmetadata

import catalog
import packs

ROOT=Path(__file__).resolve().parent/".data"/"clip-counts"


def key(source,identifier,version=""):
    return hashlib.sha256(f"{source}/{identifier}/{version}".encode()).hexdigest()


def archive(item):
    return ROOT/(key(catalog.CV,item["id"],item.get("revision",""))+".zip")


def write(path,value):
    ROOT.mkdir(parents=True,exist_ok=True,mode=0o700)
    with tempfile.NamedTemporaryFile(dir=ROOT,mode="w",delete=False) as f:
        json.dump(value,f)
    Path(f.name).replace(path)


def remember(source,identifier,counts,version=""):
    if counts:
        write(ROOT/(key(source,identifier,version)+".json"),counts)


def store_import(keys,counts):
    for source,identifier,version in keys:
        try:
            remember(source,identifier,counts,version)
        except OSError as exc:
            print("Could not cache clip counts",exc)


def read(source,identifier,version=""):
    try:
        return json.loads((ROOT/(key(source,identifier,version)+".json")).read_text())
    except (OSError,ValueError):
        return {}


def enrich(item):
    source=item.get("source")
    if not item.get("id") or source=="duboff":
        return item
    counts=read(source,item["id"],item.get("revision",""))
    return {**item,**counts}


def details(source,identifier,info):
    result=enrich(dict(info,source=source,id=identifier))
    if source==catalog.GB:
        files=[{**f,**read(source,identifier,f["id"])} for f in info["files"]]
        result["files"]=files
        if len(files)==1:
            result.update(read(source,identifier,files[0]["id"]))
    return result


def workshop_origin(entries,choice):
    # An uploaded origin belongs to the importing browser only, never the shared count store.
    origin=entries.get(str(PurePosixPath(choice).parent/"origin.json"))
    if origin:
        try:
            identifier=str(json.loads(origin[1].read_text(encoding="utf8")).get("workshopId"))
            if re.fullmatch("[0-9]{1,15}",identifier):
                return identifier
        except (ValueError,AttributeError,RecursionError):
            pass


def combined(choices):
    if not choices:
        return {}
    if len(choices)==1:
        return choices[0]
    result={"perClip":True}
    for field in ("roleCount","lineCount"):
        values=[c.get(field) for c in choices]
        if None not in values:
            result[field]=min(values)
            if max(values)>min(values):
                result[field+"Max"]=max(values)
    if any(field+"Max" in result for field in ("roleCount","lineCount")):
        # Keep paired counts so a filter cannot combine roles from one
        # scene with the number of lines from another.
        result["countPairs"]=[list(pair) for pair in dict.fromkeys(
            (c.get("roleCount"),c.get("lineCount")) for c in choices)]
    return result


# The browser only asks about visible cards. Limit each provider to one active
# archive and one queued lookup, even across multiple lobbies.
_POOLS={s:ThreadPoolExecutor(max_workers=1) for s in (catalog.GB,catalog.CV)}
_LOCK=threading.Lock()
_ACTIVE=set()
_COOLDOWN={}
_PAUSE={}


@lru_cache(maxsize=128)
def _files(identifier,period):
    return catalog.banana_info(identifier)["files"]


def resolve(source,identifier,file_id):
    if source==catalog.CV:
        item=catalog.cv_info(identifier)
        url=item["download"]
        versions=[item.get("revision","")]
    else:
        files=_files(identifier,int(time.time()/900))
        if not file_id and len(files)!=1:
            return {}
        file=next((x for x in files if not file_id or x["id"]==file_id),None)
        if not file or not file["name"].lower().endswith(".zip"):
            return {}
        url="https://gamebanana.com/dl/"+file["id"]
        versions=[file["id"]]
        if len(files)==1:
            versions.append("")
    counts=read(source,identifier,versions[0])
    if not counts.get("roleCount") or not counts.get("lineCount"):
        ROOT.mkdir(mode=0o700,parents=True,exist_ok=True)
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            counts=combined(zipmetadata.counts(url,Path(folder)))
    if counts.get("roleCount") and counts.get("lineCount"):
        for version in versions:
            remember(source,identifier,counts,version)
        return counts
    return {}


def _lookup(key):
    source,identifier,file_id=key
    retry=0
    try:
        if not resolve(*key):
            retry=3600
    except Exception as exc:
        retry=900
        reason=exc.__cause__ or exc
        if getattr(reason,"code",None)==429 or getattr(reason,"status",None)==429:
            with _LOCK:
                _PAUSE[source]=time.monotonic()+900
        print("Clip metadata unavailable",source,identifier,type(exc).__name__,flush=True)
    finally:
        with _LOCK:
            if retry:
                _COOLDOWN[key]=time.monotonic()+retry
            _ACTIVE.discard(key)


def visible(keys):
    catalog.require(isinstance(keys,list) and len(keys)<=24,"Invalid clip count request.")
    result={}
    for label in keys:
        catalog.require(isinstance(label,str) and len(label)<=160,"Invalid clip ID.")
        source,_,path=label.partition("/")
        identifier,_,file_id=path.partition("/")
        catalog.require(source in _POOLS and (not file_id or
                        source==catalog.GB and re.fullmatch("[0-9]{1,15}",file_id)),"Invalid clip source.")
        catalog.validate_id(source,identifier)
        version=catalog.cv_info(identifier).get("revision","") if source==catalog.CV else file_id
        cached=read(source,identifier,version)
        if cached.get("roleCount") and cached.get("lineCount"):
            result[label]=cached
            continue
        key=source,identifier,file_id
        now=time.monotonic()
        with _LOCK:
            if _COOLDOWN.get(key,0)>now or _PAUSE.get(source,0)>now:
                result[label]={}
            elif key not in _ACTIVE and sum(s==source for s,_,_ in _ACTIVE)<2:
                if len(_COOLDOWN)>=4096:
                    _COOLDOWN.pop(next(iter(_COOLDOWN)))
                _ACTIVE.add(key)
                _POOLS[source].submit(_lookup,key)
    return result
