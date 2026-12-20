"""Source adapters. Clients submit catalog IDs, never arbitrary URLs or filesystem paths."""
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from http.client import HTTPException
import contextlib
import json
import signal
import subprocess
import threading
import os
from pathlib import Path
import re
import time
from branding import PRODUCT
from html import unescape
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, Request

VP="voicerpacks"
VP_SITE="https://voicerpacks.com"
VP_SLUG=r"[a-z0-9][a-z0-9-]{0,159}"
VP_VERSION=r"[A-Za-z0-9_-]{12}"
USER_AGENT=f"{PRODUCT}/1.0 (community clip browser)"
GB="gamebanana"
CV="choicervoicer"
CV_SITE="https://choicervoicer.com"
CV_FILES="https://pub-d3643445511f4a59b7c1923785cafa51.r2.dev"
CV_MEDIA="https://media.choicervoicer.com"
CV_TYPES={"dub-pack":"dub","voice-pack":"voice","compilation-pack":"other"}
CV_SLUG=r"[a-z0-9][a-z0-9-]{0,119}"
CV_LOCK=threading.Lock()
STEAM={"5099290":"Dub Night Live","5259730":"Dub Party"}
SOURCES={VP:"VoicerPacks",GB:"GameBanana",CV:"Choicer Voicer","duboff":"Dub-Off",**STEAM}
MAX_PACK=1024**3
BROWSE_LIMIT=100_000_000
SIZE_POOL=ThreadPoolExecutor(max_workers=4,thread_name_prefix="catalog-size")
MAX_PAGE=10000
LOOKUP_TIMEOUT=4


class ImportProblem(Exception):
    def __init__(self,message,status=400):
        super().__init__(message)
        self.status=status


def require(test,message):
    if not test:
        raise ImportProblem(message)


def steam_file(u):
    return (u.hostname in ("steamusercontent.com","steamuserimages-a.akamaihd.net","cloud-3.steamusercontent.com",
                           "images.steamusercontent.com") or
            re.fullmatch(r"cloud-[0-9]+\.steamusercontent\.com",u.hostname or "")) and u.path.startswith("/ugc/")


def check_url(url):
    require(isinstance(url,str) and not re.search(r"[\\\x00-\x20\x7f]",url),"Unsupported file URL.")
    if re.fullmatch(re.escape(VP_SITE)+r"/(?:packs/"+VP_SLUG+r"|api/download/"+VP_VERSION+
                    r"|packs\?type=dub&origin=hosted&q=[a-zA-Z0-9_.~%+-]*&page=[0-9]{1,5})",url):
        return
    if url==CV_SITE+"/pack-index.json" or re.fullmatch(
            re.escape(CV_FILES)+r"/mods/(?:dub|voice|other)/("+CV_SLUG+r")/download/\1\.zip",url):
        return
    try:
        u=urlsplit(url)
        valid=u.scheme=="https" and u.port in (None,443) and u.username is None
    except ValueError:
        raise ImportProblem("Unsupported file URL.") from None
    require(valid and
            (u.hostname in ("steamcommunity.com","api.steampowered.com","gamebanana.com","files.gamebanana.com")
             or re.fullmatch(r"filecache[0-9]+\.gamebanana\.com",u.hostname or "") or steam_file(u)),
            "Unsupported file host.")


class SafeRedirects(HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        require(not req.full_url.startswith((VP_SITE+"/",CV_SITE+"/",CV_FILES+"/")),"Unexpected pack redirect.")
        check_url(newurl)
        return super().redirect_request(req,fp,code,msg,headers,newurl)


def connect(url,params=None,*,referer=None):
    check_url(url)
    data=urlencode(params).encode() if params else None
    req=Request(url,data=data,headers={"User-Agent":USER_AGENT,"Accept-Language":"en"})
    try:
        if referer:
            req.add_header("Referer",referer)
        lookup=urlsplit(url).hostname=="api.steampowered.com" or url.startswith(VP_SITE+"/packs")
        timeout=LOOKUP_TIMEOUT if lookup else 25
        return build_opener(SafeRedirects).open(req,timeout=timeout)
    except OSError as exc:
        raise ImportProblem("The catalog could not provide this file or listing. Try again later.",502) from exc


def fetch(url,params=None):
    with connect(url,params) as response:
        data=response.read(12*1024**2+1)
        require(len(data)<=12*1024**2,"Catalog response too large.")
        return data.decode("utf-8-sig")


def safe_preview(url):
    try:
        u=urlsplit(url)
        if u.scheme=="https" and u.hostname in ("images.gamebanana.com","images.steamusercontent.com",
                                              "steamuserimages-a.akamaihd.net"):
            return url
    except ValueError:
        pass
    return ""


def browse_size(size):
    return isinstance(size,int) and 0<size<BROWSE_LIMIT


def size_label(size):
    # Avoid rounding the largest allowed files up to the cutoff.
    return f"{size//100000/10:.1f} MB" if size>=100000 else "<0.1 MB"


@lru_cache(maxsize=2048)
def cv_size(url,period):
    # The public index only reports rounded sizes. HEAD never reads archive data.
    check_url(url)
    req=Request(url,method="HEAD",headers={"User-Agent":USER_AGENT,
                                           "Accept-Encoding":"identity"})
    with build_opener(SafeRedirects).open(req,timeout=LOOKUP_TIMEOUT) as response:
        return int(response.headers.get("Content-Length") or 0) if response.status==200 else 0


def cv_card(item):
    size=cv_size(item["download"],int(time.time()/900))
    if not browse_size(size):
        return None
    detail=" / ".join(x for x in (item["detail"],size_label(size)) if x)
    return dict(item,sizeBytes=size,detail=detail)


def sized_card(item):
    try:
        if item["source"]==CV:
            return cv_card(item)
        files=banana_info(item["id"])["files"]
        size=min(f["size"] for f in files)
        label=("from " if len(files)>1 else "")+size_label(size)
        return dict(item,sizeBytes=size,detail=item["detail"]+" / "+label)
    except (ImportProblem,HTTPException,OSError,KeyError,ValueError,TypeError):
        # One missing or unsupported file should not hide the rest of a page.
        return None


def sized_page(items):
    return [card for card in SIZE_POOL.map(sized_card,items) if card is not None]


def banana_results(payload):
    result=[]
    for row in payload.get("_aRecords",[]):
        if (row.get("_aGame",{}).get("_idRow")!=20674 or row.get("_sModelName")!="Mod"
            or not row.get("_bHasFiles") or row.get("_bIsObsolete")):
            continue
        key=str(row["_idRow"])
        if not re.fullmatch("[0-9]{1,15}",key):
            continue
        images=(row.get("_aPreviewMedia") or {}).get("_aImages") or [{}]
        image=images[0]
        url=image.get("_sBaseUrl","")+"/"+(image.get("_sFile530") or image.get("_sFile",""))
        result.append(dict(id=key,title=row["_sName"],source=GB,preview=safe_preview(url),
                           detail=(row.get("_aRootCategory") or {}).get("_sName","Voice pack"),
                           url="https://gamebanana.com/mods/"+key))
    return sized_page(result)


def workshop_counts(row):
    result={}
    for entry in row.get("tags",[]):
        tag=entry.get("tag","") if isinstance(entry,dict) else ""
        found=re.fullmatch(r"(\d+)\s+(roles?|lines?)",tag.strip(),re.I)
        if found:
            result["roleCount" if found[2].lower().startswith("role") else "lineCount"]=int(found[1])
    return result


def workshop_results(html,app,page):
    match=re.search(r'<script[^>]+id="valve-ssr-data"[^>]*>(.*?)</script>',html,re.S)
    require(match,"Could not read this Workshop page.")
    data=json.loads(match[1])["renderContext"]["queryData"]
    queries=json.loads(data) if isinstance(data,str) else data
    for query in queries["queries"]:
        payload=query.get("state",{}).get("data")
        if not isinstance(payload,dict) or "results" not in payload or "total_count" not in payload:
            continue
        items=[]
        for row in payload["results"]:
            if str(row.get("consumer_appid"))!=app or row.get("file_type")!=0 or row.get("banned"):
                continue
            key=str(row["publishedfileid"])
            if not re.fullmatch("[0-9]{1,15}",key):
                continue
            try:
                size=int(row.get("file_size") or 0)
            except (TypeError,ValueError):
                continue
            if not browse_size(size):
                continue
            items.append(dict(id=key,title=row["title"],source=app,preview=safe_preview(row.get("preview_url","")),
                              detail=size_label(size),sizeBytes=size,**workshop_counts(row),
                              url="https://steamcommunity.com/sharedfiles/filedetails/?id="+key))
        pages=payload.get("total_pages")
        more=page<int(pages) if pages is not None else page*30<int(payload["total_count"])
        return items,more
    if '"total_count":0' in data:
        return [],False
    raise ImportProblem("Workshop search is unavailable.")


@lru_cache(maxsize=1)
def cv_index(period):
    """One public index for search, pasted links and server-side archive resolution."""
    rows=json.loads(fetch(CV_SITE+"/pack-index.json"))
    require(isinstance(rows,list),"Could not read the Choicer Voicer index.")
    items={}
    for row in rows:
        if not isinstance(row,dict):
            continue
        slug=row.get("slug")
        folder=CV_TYPES.get(row.get("modType"))
        if (not folder or row.get("hostingStatus")!="self-hosted-authorized" or
                not isinstance(slug,str) or not re.fullmatch(CV_SLUG,slug)):
            continue
        # A few listings use a numeric media directory under a descriptive page slug.
        root="/mods/"+folder+"/"
        suffix=slug.rsplit("-",1)[-1]
        numeric_cover=CV_MEDIA+root+suffix+"/web/cover.webp"
        asset=suffix if suffix.isdigit() and row.get("thumbnail")==numeric_cover else slug
        base=root+asset
        cover=CV_MEDIA+base+"/web/cover.webp"
        title=str(row.get("title") or slug)[:180]
        summary=str(row.get("summaryValue") or "")
        counts={}
        lines=re.fullmatch(r"(?:(\d+:\d+)\s*-\s*)?(\d+)\s+dub clips?",summary,re.I)
        if folder=="dub" and lines:
            counts["lineCount"]=int(lines[2])
            summary=lines[1] or ""
        if folder=="voice":
            counts.update(roleCount=1,lineCount=1,perClip=True)
        size=str(row.get("fileSize") or "")
        counts["packSize"]=size
        counts["revision"]=str(row.get("updatedAt") or "")+"/"+size
        detail=summary
        item=dict(source=CV,id=slug,title=title,detail=detail[:140],url=CV_SITE+"/packs/"+slug+"/",
                  preview=cover if row.get("thumbnail")==cover else "",
                  download=CV_FILES+base+"/download/"+asset+".zip",**counts)
        text=" ".join(str(row.get(k) or "") for k in ("searchText","creator","language","modType"))
        items[slug]=(item,(title+" "+slug+" "+text).casefold())
    require(items,"No compatible Choicer Voicer packs found.")
    return items


def cv_items():
    # Serialize the first fetch so simultaneous lobbies share a single index download.
    with CV_LOCK:
        return cv_index(int(time.time()/900))


def cv_page(query,page):
    words=query.casefold().split()
    matches=[item for item,text in cv_items().values() if all(word in text for word in words)]
    if words:
        phrase=" ".join(words)
        matches.sort(key=lambda item:phrase not in item["title"].casefold())
    start=(page-1)*15
    return sized_page(matches[start:start+15]),len(matches)>start+15


def cv_info(key):
    entry=cv_items().get(key)
    require(entry,"This Choicer Voicer pack is unavailable. Choose a dub, voice or compilation pack.")
    return entry[0]


def cv_browse_info(key):
    try:
        card=cv_card(cv_info(key))
    except (HTTPException,OSError,ValueError) as exc:
        raise ImportProblem("Could not verify this pack's size.") from exc
    require(card,"Choose a pack under 100 MB with a known file size.")
    return card


def cv_download(key,folder):
    item=cv_info(key)
    import clipcounts
    cached=clipcounts.archive(item)
    return item["title"],cached if cached.is_file() else download(item["download"],None,folder)


# VoicerPacks publishes 24 links per search page. Only the individual
# listing includes the file size and the ID of the hosted version.
VP_BATCH=6
VP_POOL=ThreadPoolExecutor(max_workers=3,thread_name_prefix="voicerpacks")


@lru_cache(maxsize=128)
def vp_listing(query,page,period):
    params={"type":"dub","origin":"hosted","q":query,"page":page}
    html=fetch(VP_SITE+"/packs?"+urlencode(params))
    links=re.findall(r'<a\b[^>]*\bhref="/packs/('+VP_SLUG+r')"',html)
    more=any(parse_qs(urlsplit(unescape(link)).query).get("page")==[str(page+1)]
             for link in re.findall(r'<a\b[^>]*\bhref="(/packs\?[^"]+)"',html))
    require(links or 'value="hosted"' in html,"VoicerPacks search is unavailable.")
    return list(dict.fromkeys(links)),more


def vp_counts(summary,html):
    # The site's "Clips" stat counts assets. Only use explicit totals from
    # the creator's summary and description, never related packs or comments.
    about=re.search(r'<section\b[^>]*\baria-labelledby="about-heading"[^>]*>(.*?)</section>',html,re.S)
    description=unescape(re.sub(r"<[^>]*>"," ",about[1])) if about else ""
    text=(summary if isinstance(summary,str) else "")+"\n"+description
    words="zero one two three four five six seven eight nine ten eleven twelve".split()
    number=r"([1-9][0-9]{0,4}|"+"|".join(words[1:])+")"
    counts={}
    for field,label in (("lineCount",r"(?:(?:dubbed|timed|dialogue|voice) )?lines?"),
                        ("roleCount",r"(?:speaking |playable )?(?:roles?|characters?|speakers?)")):
        values=set()
        pattern=r"(?<![\w.,+\-\u2013\u2014])"+number+r"\s+"+label+r"\b(?!\s+(?:each|per|for each)\b)"
        for match in re.finditer(pattern,text.lower()):
            before=text[max(0,match.start()-32):match.start()]
            if re.search(r"(?:\d\s*(?:-|to|or|/|\u2013|\u2014)|\b(?:about|around|over|nearly|at least|up to))\s*$",before,re.I):
                continue
            value=match[1]
            values.add(int(value) if value.isdigit() else words.index(value))
        if len(values)==1:
            counts[field]=values.pop()
    return counts


def vp_parse(key,html):
    url=VP_SITE+"/packs/"+key
    # Require both the category badge and the hosted download button.
    # Read the button's serialized properties as data, never run page scripts.
    badges=html.partition("<h1")[0]
    props=html.replace(r'\"','"')
    version=re.search(r'\{"packSlug":"'+re.escape(key)+
                      r'","versionId":"('+VP_VERSION+r')","external":"\$undefined"\}',props)
    require(version and re.search(r'<span\b[^>]*>Dub Packs</span>',badges)
            and ">Validated upload</span>" in badges,
            "Choose a dub pack hosted directly on VoicerPacks.")
    schema=re.search(r'<script type="application/ld\+json">(.*?)</script>',html,re.S)
    require(schema,"Missing VoicerPacks listing.")
    work=next((obj for obj in json.loads(schema[1]) if isinstance(obj,dict)
               and obj.get("@type")=="CreativeWork" and obj.get("url")==url),None)
    require(work and work.get("name"),"Unexpected VoicerPacks listing.")
    stats=re.search(r'<aside aria-label="Download and stats"[^>]*>(.*?)</aside>',html,re.S)
    label=stats and re.search(r'File size</dt><dd[^>]*>(\d+(?:\.\d+)?) (KB|MB)</dd>',stats[1])
    require(label,"VoicerPacks did not publish a usable file size.")
    # The site reports binary units rounded to a decimal place. Exclude
    # ambiguous sizes at the cutoff and enforce the exact byte limit on GET.
    units=1024 if label[2]=="KB" else 1024**2
    amount=float(label[1])
    require(amount>0 and (amount+0.05)*units<=BROWSE_LIMIT,
            "Choose a pack under 100 MB.")
    detail=" / ".join(filter(None,[work.get("author",{}).get("name",""),label[1]+" "+label[2]]))
    preview=""
    return dict(source=VP,id=key,title=work["name"][:180],detail=detail[:160],url=url,
                revision=version[1],preview=preview,sizeBytes=round(amount*units),sizeApproximate=True,
                **vp_counts(work.get("description"),html))


@lru_cache(maxsize=512)
def vp_profile(key,period):
    html=fetch(VP_SITE+"/packs/"+key)
    try:
        return vp_parse(key,html)
    except (ValueError,TypeError,AttributeError,KeyError) as exc:
        raise ImportProblem("Could not read this VoicerPacks listing.") from exc


def vp_info(key):
    import vp_cache
    validate_id(VP,key)
    local=vp_cache.cached(key)
    if local:
        local.pop("sha256",None)
        return local
    return vp_profile(key,int(time.time()/900))


def vp_result(key):
    try:
        return vp_info(key)
    except (ImportProblem,OSError,HTTPException):
        return None


def local_vp(query):
    import vp_cache
    keys=sorted(p.stem for p in vp_cache.ROOT.glob("*.json") if re.fullmatch(VP_SLUG,p.stem))
    if not keys:
        return None
    tokens=query.casefold().split()
    matches=[]
    for key in keys:
        row=vp_cache.cached(key)
        if not row:
            continue
        text=" ".join((key,row["title"],row.get("detail",""))).casefold()
        if all(t in text for t in tokens):
            row.pop("sha256",None)
            matches.append(row)
    return matches


def vp_page(query,page,period):
    index,offset=divmod(page-1,24//VP_BATCH)
    try:
        keys,more=vp_listing(query,index+1,period)
    except (ImportProblem,OSError,HTTPException):
        matches=local_vp(query)
        if matches is None:
            raise
        start=(page-1)*VP_BATCH
        return matches[start:start+VP_BATCH],len(matches)>start+VP_BATCH
    start=offset*VP_BATCH
    batch=keys[start:start+VP_BATCH]
    items=[item for item in VP_POOL.map(vp_result,batch) if item]
    return items,more or len(keys)>start+VP_BATCH


def vp_download(item,folder):
    import vp_cache
    if vp_cache.cached(item["id"],item["revision"],verify=True):
        return vp_cache.ROOT/(item["revision"]+".zip")
    url=VP_SITE+"/api/download/"+item["revision"]
    return download(url,None,folder,limit=BROWSE_LIMIT-1,referer=item["url"])


@lru_cache(maxsize=180)
def page_items(source,query,page,period):
    if source=='duboff':
        import duboff
        return duboff.search(query,page)
    if source==VP:
        return vp_page(query,page,period)
    if source==CV:
        return cv_page(query,page)
    if source==GB:
        if query:
            params={"_idGameRow":20674,"_sModelName":"Mod","_sSearchString":query,"_nPage":page}
            endpoint="Util/Search/Results"
        else:
            params={"_aFilters[Generic_Game]":20674,"_nPerpage":15,"_nPage":page}
            endpoint="Mod/Index"
        payload=json.loads(fetch("https://gamebanana.com/apiv11/"+endpoint+"?"+urlencode(params)))
        meta=payload.get("_aMetadata") or {}
        size=int(meta.get("_nPerpage") or 15)
        total=meta.get("_nRecordCount")
        more=page*size<int(total) if total is not None else len(payload.get("_aRecords",[]))>=size
        return banana_results(payload),more
    params={"appid":source,"l":"english","p":page,"searchtext":query,
            "browsesort":"textsearch" if query else "trend"}
    return workshop_results(fetch("https://steamcommunity.com/workshop/browse/?"+urlencode(params)),source,page)


CATALOG_CONFIG=Path(__file__).resolve().parent/"config"/"catalog.json"


def search_workshops():
    # Read on each request so changing the setting never requires a lobby restart.
    try:
        config=json.loads(CATALOG_CONFIG.read_text(encoding="utf8"))
    except (OSError,ValueError):
        config={}
    enabled=isinstance(config,dict) and config.get("dubPartySearch") is True
    return list(STEAM) if enabled else ["5099290"]


def search(data):
    query=str(data.get("query","")).strip()
    page=int(data.get("page",1))
    selected=data.get("source","all")
    workshops=search_workshops()
    searchable=[GB,CV,VP,"duboff",*workshops]
    require(len(query)<=100 and 1<=page<=MAX_PAGE and (selected in ("all","workshops") or selected in searchable),"Invalid search.")
    sources={"all":searchable,"workshops":workshops}.get(selected,[selected])
    # Count controls can evaluate both local indexes immediately without
    # walking external search pages or fetching any media.
    if data.get("localOnly") is True:
        import duboff
        items=[]
        if "duboff" in sources and (duboff.ROOT/"index.json").is_file():
            items.extend(duboff.search(query,None)[0])
        if VP in sources:
            items.extend(local_vp(query) or [])
        return dict(items=items,errors={},more=False,nextSources=[])
    remaining=data.get("remaining",sources)
    require(isinstance(remaining,list) and 0<len(remaining)<=len(sources) and
            all(k in sources for k in remaining),"Invalid search sources.")
    errors={}
    rows=[]
    following=[]
    period=int(time.time()/300)
    with ThreadPoolExecutor(max_workers=len(remaining)) as pool:
        jobs={k:pool.submit(page_items,k,query,page,period) for k in sources if k in remaining}
        for k,job in jobs.items():
            try:
                items,more=job.result()
                rows.append(items)
                if more and page<MAX_PAGE:
                    following.append(k)
            except Exception as error:
                print("Catalog search",k,type(error).__name__)
                errors[k]="Could not reach "+SOURCES[k]+". Try again later."
    items=[row[i] for i in range(max(map(len,rows),default=0)) for row in rows if i<len(row)]
    return dict(items=items,errors=errors,more=bool(following),nextSources=following)


def validate_id(source,key,lookup=False):
    if source==VP:
        require(isinstance(key,str) and re.fullmatch(VP_SLUG,key),"Invalid VoicerPacks ID.")
        return
    if source=="duboff":
        import duboff
        require(isinstance(key,str) and re.fullmatch(duboff.SLUG,key),"Invalid scene ID.")
        return
    require((source in SOURCES or (lookup and source=="steam")) and isinstance(key,str)
            and re.fullmatch(CV_SLUG if source==CV else "[0-9]{1,15}",key),"Invalid pack ID.")


def banana_info(key):
    info=_banana_profile(key,int(time.time()/900))
    require(info["files"],"No supported, unflagged archive under 100 MB is available for this submission.")
    return info


@lru_cache(maxsize=2048)
def _banana_profile(key,period):
    row=json.loads(fetch(f"https://gamebanana.com/apiv11/Mod/{key}/ProfilePage"))
    require(str(row.get("_idRow"))==key and row["_aGame"]["_idRow"]==20674,"Not a Choicer Voicer submission.")
    files=[]
    for item in row.get("_aFiles",[]):
        try:
            size=int(item.get("_nFilesize") or 0)
        except (TypeError,ValueError):
            continue
        if item.get("_bIsArchived") or not browse_size(size):
            continue
        if item.get("_sAvResult") not in ("clean",None,"") or item.get("_sAnalysisResult") not in ("ok",None,""):
            continue
        filename=item["_sFile"]
        if filename.lower().endswith((".zip",".rar",".7z")):
            files.append(dict(id=str(int(item["_idRow"])),name=filename,size=size))
    return dict(title=row["_sName"][:90],files=files)


def banana_download(key,file_id,folder):
    info=banana_info(key)
    item=next((f for f in info["files"] if f["id"]==file_id),None)
    require(item,"That version is unavailable. Search again.")
    return info["title"],download("https://gamebanana.com/dl/"+file_id,item["size"],folder),len(info["files"])==1


def download(url,size,folder,limit=MAX_PACK,*,referer=None):
    path=folder/"download.bin"
    request=connect(url,referer=referer) if referer else connect(url)
    with request as response,path.open("xb") as dest:
        if size is None:
            length=response.headers.get("Content-Length")
            if length is not None:
                size=int(length)
                require(0<size<=limit,"Archive exceeds the download limit or is empty.")
            elif limit<MAX_PACK:
                raise ImportProblem("Unknown archive size.")
        while block:=response.read(min(1024**2,limit-dest.tell()+1)):
            require(dest.tell()+len(block)<=limit,"Archive exceeds the download limit.")
            dest.write(block)
        require(dest.tell() and (size is None or dest.tell()==size),"Incomplete download. Please retry.")
    return path


# SteamCMD self-updates and shares client state. Never run two jobs against it.
_STEAM_LOCK=threading.Lock()


def steamcmd_path():
    value=os.environ.get("DUB_STEAMCMD","")
    if os.name=="posix" and value and os.path.isabs(value) and os.path.isfile(value) and os.access(value,os.X_OK):
        return value
    return None


def new_workshop_log(path,previous,app,key):
    """SteamCMD sometimes reports only 'Failure' on stdout. Inspect just this job."""
    try:
        with path.open("rb") as f:
            size=os.fstat(f.fileno()).st_size
            start=previous if previous<=size else 0
            f.seek(max(start,size-65536))
            lines=f.read(65536).decode("utf-8","replace").splitlines()
    except OSError:
        return ""
    prefix=f"[AppID {app}]"
    relevant=[line for line in lines if prefix in line]
    for i,line in enumerate(relevant):
        if f"Download item {key} requested" in line:
            return "\n".join(relevant[i:])
    return ""


def fetch_workshop(exe,app,key,folder):
    validate_id(app,key)
    require(app in STEAM,"Unsupported Workshop.")
    if not _STEAM_LOCK.acquire(timeout=5):
        raise ImportProblem("Another Workshop download is in progress. Try again shortly.",409)
    try:
        target=(folder/"workshop").resolve()
        target.mkdir(mode=0o700)
        log=Path.home()/"Steam/logs/workshop_log.txt"
        offset=0
        with contextlib.suppress(OSError):
            offset=log.stat().st_size
        args=[exe,"+@ShutdownOnFailedCommand","1","+@NoPromptForPassword","1",
              "+force_install_dir",str(target),"+login","anonymous",
              "+workshop_download_item",app,key,"validate","+quit"]
        # Only validated numeric IDs reach the Steam console. No shell or player credentials.
        try:
            with subprocess.Popen(args,cwd=Path(exe).parent,stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                                  start_new_session=True) as job:
                try:
                    output=job.communicate(timeout=240)[0].decode("utf-8","replace")
                except subprocess.TimeoutExpired:
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(job.pid,signal.SIGKILL)
                    job.communicate()
                    raise ImportProblem("SteamCMD timed out. Retry or select the item folder.",504)
        except OSError as exc:
            raise ImportProblem("Could not start SteamCMD. Select the item folder or check the server installation.",503) from exc
        item=target/"steamapps"/"workshop"/"content"/app/key
        if (job.returncode or not item.is_dir() or item.resolve()!=item or
                not re.search(r"Success\.\s+Downloaded item\s+"+key+r"\b",output,re.I)):
            output+="\n"+new_workshop_log(log,offset,app,key)
            if "missing decryption key" in output.lower():
                raise ImportProblem("Steam did not provide the decryption key for this anonymous download. Use the Steam console with an eligible account, then select the item folder.",403)
            if re.search(r"Access Denied|No subscription|Not subscribed|No license|not available from this account",output,re.I):
                raise ImportProblem("Steam denied anonymous access to this item. Use the Steam console with an eligible account or select its folder.",403)
            raise ImportProblem("SteamCMD could not download this item anonymously. Retry or select the item folder.",502)
        return item
    finally:
        _STEAM_LOCK.release()


def steam_info(app,key):
    validate_id(app,key,lookup=True)
    payload=json.loads(fetch("https://api.steampowered.com/ISteamRemoteStorage/GetPublishedFileDetails/v1/",
                             {"itemcount":1,"publishedfileids[0]":key}))
    row=payload["response"]["publishedfiledetails"][0]
    source=str(row.get("consumer_app_id"))
    require(row.get("result")==1 and source in STEAM and app in ("steam",source) and not row.get("banned")
            and row.get("visibility")==0 and row.get("publishedfileid")==key,"This Workshop item is unavailable.")
    size=int(row.get("file_size",0))
    require(browse_size(size),"Choose a Workshop item under 100 MB with a known file size.")
    url=row.get("file_url") or ""
    if url:
        require(steam_file(urlsplit(url)) and url.startswith("https://"),"Unsupported Steam download location.")
        check_url(url)
    return dict(title=row["title"][:90],source=source,sizeBytes=size,direct=bool(url),steamcmd=bool(steamcmd_path()),
                installed=bool(steam_folder(source,key)),**workshop_counts(row)),url,size,row.get("filename") or ""


def check_gg_url(url):
    # A download link comes from GGNetwork, never from the browser.
    try:
        u=urlsplit(url)
        ok=(u.scheme=="https" and u.port in (None,443) and u.username is None
            and re.fullmatch(r"(?:[a-z0-9-]+\.)*ggntw\.com",u.hostname or "")
            and not re.search(r"[\\\x00-\x20\x7f]",url))
    except (TypeError,ValueError):
        ok=False
    require(ok,"GGNetwork returned an unsupported download location.")


class GGRedirects(HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        check_gg_url(newurl)
        return super().redirect_request(req,fp,code,msg,headers,newurl)


def gg_open(url,data=None):
    check_gg_url(url)
    headers={"User-Agent":USER_AGENT}
    if data is not None:
        headers["Content-Type"]="application/json"
    return build_opener(GGRedirects).open(Request(url,headers=headers,data=data),timeout=LOOKUP_TIMEOUT if data is not None else 25)


def gg_lookup(app,key):
    validate_id(app,key)
    require(app in STEAM,"Unsupported Workshop.")
    payload=json.dumps({"url":"https://steamcommunity.com/sharedfiles/filedetails/?id="+key}).encode()
    try:
        with gg_open("https://api.ggntw.com/steam.request",payload) as response:
            raw=response.read(65537)
            require(len(raw)<=65536,"GGNetwork response too large.")
            row=json.loads(raw)
    except (OSError,ValueError,HTTPException) as exc:
        raise ImportProblem("GGNetwork lookup failed.",502) from exc
    if not isinstance(row,dict) or row.get("result")!=1 or not row.get("url"):
        return None
    require(isinstance(row["url"],str) and str(row.get("game",app))==app
            and str(row.get("publishedfileid",key))==key,"GGNetwork returned an unrelated item.")
    check_gg_url(row["url"])
    return row["url"]


def gg_download(url,folder):
    path=folder/"ggnetwork.bin"
    try:
        with gg_open(url) as response,path.open("xb") as dest:
            length=response.headers.get("Content-Length")
            if length is not None:
                require(0<int(length)<=MAX_PACK,"Only packs up to 1 GiB are supported.")
            while block:=response.read(1024**2):
                require(dest.tell()+len(block)<=MAX_PACK,"This pack exceeds 1 GiB.")
                dest.write(block)
            require(dest.tell() and (length is None or dest.tell()==int(length)),
                    "Incomplete GGNetwork file. Try the ZIP import.")
    except (OSError,ValueError,HTTPException) as exc:
        raise ImportProblem("GGNetwork could not deliver this file.",502) from exc
    return path


def steam_download(app,key,folder,provider="steam"):
    require(provider in ("steam","ggnetwork","auto"),"Unknown Workshop provider.")
    info,url,size,filename=steam_info(app,key)
    title=info["title"]
    if provider!="ggnetwork":
        path=steam_folder(app,key)
        if path:
            return title,path,None
        if url:
            return title,download(url,size,folder),filename
    if provider!="steam":
        cached=gg_lookup(app,key)
        if cached:
            return title,gg_download(cached,folder),None
        raise ImportProblem("No download available.",404)
    exe=steamcmd_path()
    require(exe,"Steam has no public download for this item. Select its Workshop folder.")
    return title,fetch_workshop(exe,app,key,folder),None

def steam_folder(app,key):
    validate_id(app,key)
    roots=[Path(x) for x in os.environ.get("DUB_STEAM_LIBRARIES","").split(os.pathsep) if x]
    steam=Path(os.environ.get("ProgramFiles(x86)",r"C:\Program Files (x86)"))/"Steam" if os.name=="nt" else Path.home()/".local/share/Steam"
    roots.append(steam)
    config=steam/"steamapps/libraryfolders.vdf"
    if config.is_file():
        locations=re.findall(r'"path"\s+"([^"]+)"',config.read_text(encoding="utf8",errors="ignore"))
        roots.extend(Path(x.replace("\\\\","\\")) for x in locations)
    for root in roots:
        base=root/"steamapps/workshop/content"/app
        item=base/key
        if item.is_dir() and item.resolve().parent==base.resolve() and not item.is_symlink():
            return item
    return None
