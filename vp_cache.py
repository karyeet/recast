"""Local store for directly hosted VoicerPacks dub archives. Run once to sync."""
import argparse
import email.utils
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import time
import zipfile

import catalog
from catalog import require, ImportProblem

ROOT=Path(__file__).resolve().parent/".data"/"voicerpacks"


def digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle,"sha256").hexdigest()


def cached(slug,revision=None,verify=False):
    catalog.validate_id(catalog.VP,slug)
    try:
        row=json.loads((ROOT/(slug+".json")).read_text(encoding="utf8"))
        version=row["revision"]
        if (row["id"]!=slug or row["source"]!=catalog.VP or not re.fullmatch(catalog.VP_VERSION,version)
                or (revision is not None and version!=revision)):
            return None
        path=ROOT/(version+".zip")
        if (not path.is_file() or path.is_symlink() or not 0<path.stat().st_size==row["sizeBytes"]<catalog.BROWSE_LIMIT
                or (verify and digest(path)!=row["sha256"])):
            return None
        return row
    except (KeyError,OSError,ValueError,TypeError):
        return None


def store(info,checksums):
    import packs
    import clipcounts
    key,version=info["id"],info["revision"]
    catalog.validate_id(catalog.VP,key)
    require(re.fullmatch(catalog.VP_VERSION,version),"Invalid revision.")
    if cached(key,version,verify=True):
        return "cached"
    ROOT.mkdir(mode=0o700,parents=True,exist_ok=True)
    require(shutil.disk_usage(ROOT).free>3*1024**3,"Insufficient free space.")
    with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
        folder=Path(tmp)
        path=catalog.vp_download(info,folder)
        checksum=digest(path)
        require(not checksums or checksum[:16] in checksums,"Listing checksum mismatch.")
        require(zipfile.is_zipfile(path),"Expected a ZIP.")
        entries=packs.scan(path,folder/"checked")
        choices=packs.choices(entries)
        require(choices,"No playable media.")
        counts=clipcounts.combined(packs.choice_counts(entries,choices))
        row=dict(info,sizeBytes=path.stat().st_size,sizeApproximate=False,sha256=checksum)
        row.update(counts)
        metadata=folder/"metadata.json"
        metadata.write_text(json.dumps(row),encoding="utf8")
        path.chmod(0o600)
        path.replace(ROOT/(version+".zip"))
        metadata.replace(ROOT/(key+".json"))
        return "saved" if counts.get("lineCount") else "no script"


def retry_delay(error,attempt):
    value=error.headers.get("Retry-After","").strip() if error.headers else ""
    if value.isdecimal():
        return max(30,int(value))
    if value:
        try:
            return max(30,int(email.utils.parsedate_to_datetime(value).timestamp()-time.time())+1)
        except (TypeError,ValueError,OverflowError):
            pass
    return min(3600,300*3**attempt)


def paced(fn,*args):
    # A single worker sleeps for the entire server cooldown, including for
    # index requests. Never retry a rate limit against another host.
    for attempt in range(6):
        time.sleep(1.5)
        try:
            return fn(*args)
        except ImportProblem as exc:
            cause=exc.__cause__
            if getattr(cause,"code",None)!=429:
                raise
            wait=retry_delay(cause,attempt)
            print("VoicerPacks rate limit on",fn.__name__,"pause",wait,"seconds",flush=True)
            if attempt==5:
                raise
            time.sleep(wait)


def sync(resume=False):
    os.umask(0o077)
    slugs={}
    for page in range(1,101):
        items,more=paced(catalog.vp_listing,"",page,0)
        slugs.update(dict.fromkeys(items))
        if not more:
            break
    print("Hosted listings:",len(slugs),flush=True)
    for i,key in enumerate(slugs,1):
        if resume and cached(key,verify=True):
            print(i,key,"cached",flush=True)
            continue
        try:
            html=paced(catalog.fetch,catalog.VP_SITE+"/packs/"+key)
            info=catalog.vp_parse(key,html)
            checksums=set(re.findall(r"sha256\s*(?:<!-- -->)?([a-f0-9]{16})",html))
            status=paced(store,info,checksums)
        except Exception as exc:
            cause=exc.__cause__ or exc
            if getattr(cause,"code",None)==429:
                raise SystemExit("Rate limited. Stopping at "+key)
            if (isinstance(exc,OSError) and exc.errno==28) or str(exc)=="Insufficient free space.":
                raise
            status=str(exc)[:130] if isinstance(exc,ImportProblem) else type(exc).__name__
        print(i,key,status,flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--resume",action="store_true",help="Skip listings with verified local ZIPs")
    sync(parser.parse_args().resume)
