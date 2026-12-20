"""Select supported data only. Never extract archive paths or permissions."""
import configparser
import contextlib
import ctypes as C
import ctypes.util
import json
import io
import math
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import unicodedata
import zipfile

from catalog import ImportProblem,require,MAX_PACK

VIDEO={".mp4",".m4v",".ogv",".webm",".mkv",".mov",".avi",".mpeg",".mpg"}
AUDIO={".ogg",".oga",".wav",".mp3",".flac",".opus",".aac",".m4a"}
IMAGE={".png",".jpg",".jpeg",".webp",".gif",".bmp"}
TEXT={".json",".ini",".txt",".srt",".vtt",".csv",".lrc"}
LIMIT=2*MAX_PACK
BLOCK=256*1024
MAX_ENTRIES=4096
PROGRAM=re.compile(r"\.(exe|dll|scr|msi|com|bat|cmd|ps1|sh|vbs|hta|jar|pif|lnk|js|py|app|apk|so|dylib)(?:[./]|$)",re.I)
DENIED="Pack rejected. An entry is unsafe, encrypted or contains disguised binary data."
BINARY=(b"MZ",b"\x7fELF",b"#!",b"\xca\xfe\xba\xbe",b"\xcf\xfa\xed\xfe",b"\xfe\xed\xfa\xcf",
        b"\xce\xfa\xed\xfe",b"\xfe\xed\xfa\xce",b"\0asm",b"PK\x03\x04",b"7z\xbc\xaf\x27\x1c",b"Rar!")

def valid_name(name):
    name=unicodedata.normalize("NFKC",name).replace("\\","/")
    parts=name.split("/")
    require(0<len(name)<=512 and len(parts)<=20 and
            all(p and not p.endswith((" ",".")) and ":" not in p for p in parts)
            and not re.search(r"[\x00-\x1f\u202a-\u202e\u2066-\u2069]",name),"Unsafe filename in pack.")
    return name


def signature(ext,b):
    require(not b.lstrip().startswith(BINARY),DENIED)
    if ext in TEXT:
        return
    if ext in {".mp4",".mov",".m4a",".m4v"}:ok=b[4:8] in (b"ftyp",b"moov",b"mdat",b"wide")
    elif ext in {".ogg",".oga",".opus",".ogv"}:ok=b.startswith(b"OggS")
    elif ext in {".mkv",".webm"}:ok=b.startswith(b"\x1aE\xdf\xa3")
    elif ext in {".avi",".wav",".webp"}:
        ok=b.startswith(b"RIFF") and b[8:12]=={".avi":b"AVI ",".wav":b"WAVE",".webp":b"WEBP"}[ext]
    elif ext in {".mp3",".aac"}:ok=b.startswith(b"ID3") or (len(b)>1 and b[0]==255 and b[1]&224==224)
    elif ext in {".mpeg",".mpg"}:ok=b.startswith(b"\x00\x00\x01")
    else:
        magic={".png":b"\x89PNG\r\n\x1a\n",".jpg":b"\xff\xd8\xff",".jpeg":b"\xff\xd8\xff",
               ".bmp":b"BM",".gif":b"GIF8",".flac":b"fLaC"}
        ok=ext in magic and b.startswith(magic[ext])
    require(ok,"Pack rejected. File contents do not match the media type.")


class PackReader(io.BufferedReader):
    """Bound ZIP directory reads before ZipFile allocates its entry table."""
    max_read=4*1024**2

    def read(self,size=-1):
        amount=size if size>=0 else os.fstat(self.fileno()).st_size-self.tell()
        require(amount<=self.max_read,"ZIP directory or block is too large.")
        return super().read(size)


class Scanner:
    def __init__(self,folder):
        self.folder=folder
        self.entries={}
        self.size=0
        self.count=0

    def select(self,name,size):
        """Check paths and quotas even for ignored files, before opening a ZIP member."""
        name=valid_name(name)
        self.count+=1
        self.size+=size
        require(0<=size<=MAX_PACK and self.size<=LIMIT and self.count<=MAX_ENTRIES,"Pack exceeds safe size limits.")
        ext=PurePosixPath(name).suffix.lower()
        if ext not in VIDEO|AUDIO|IMAGE|TEXT or PROGRAM.search(name):
            return None
        require(ext not in TEXT or size<=8*1024**2,"Pack metadata is too large.")
        require(name.casefold() not in self.entries,"Pack contains duplicate names.")
        return name,size,ext

    def copy(self,selected,read):
        name,size,ext=selected
        first=read(min(4096,size)) if size else b""
        require(len(first)==min(4096,size),"Invalid file size in pack.")
        signature(ext,first)
        dest=self.folder/(str(self.count)+ext)
        # Never copy an archive path or its Unix permission bits to the filesystem.
        with open(dest,"xb",opener=lambda path,flags:os.open(path,flags,0o600)) as f:
            f.write(first)
            remaining=size-len(first)
            while remaining:
                block=read(min(BLOCK,remaining))
                require(0<len(block)<=remaining,"Invalid file size in pack.")
                f.write(block)
                remaining-=len(block)
        if ext in TEXT:
            raw=dest.read_bytes()
            text=raw.decode("utf-8-sig") if not raw.startswith((b"\xff\xfe",b"\xfe\xff")) else raw.decode("utf-16")
            require("\x00" not in text and not text.lstrip().lower().startswith(("#!","<script","@echo off")),DENIED)
            dest.write_text(text,encoding="utf8")
        self.entries[name.casefold()]=(name,dest)

    def file(self,name,path,size):
        selected=self.select(name,size)
        if selected:
            with path.open("rb") as f:
                self.copy(selected,f.read)

    def directory(self,root,parent=None):
        for path in (parent or root).iterdir():
            mode=path.lstat()
            require(not stat.S_ISLNK(mode.st_mode) and not getattr(mode,"st_file_attributes",0)&0x400
                    and path.resolve().is_relative_to(root.resolve()),"Links are not allowed inside packs.")
            name=valid_name(path.relative_to(root).as_posix())
            if path.is_dir():
                self.count+=1
                require(self.count<=MAX_ENTRIES,"Too many entries.")
                self.directory(root,path)
                continue
            require(stat.S_ISREG(mode.st_mode) and mode.st_nlink==1,DENIED)
            self.file(name,path,mode.st_size)

    def uploaded_folder(self,path):
        with path.open("rb") as f:
            size=int.from_bytes(f.read(4),"big")
            require(0<size<=1024**2,"Invalid folder manifest.")
            for name,length in json.loads(f.read(size)):
                selected=self.select(name,int(length))
                if selected:
                    self.copy(selected,f.read)
                else:
                    f.seek(int(length),os.SEEK_CUR)
            require(f.tell()==path.stat().st_size,"Invalid folder size.")

    def archive(self,path):
        with path.open("rb") as f:
            head=f.read(8)
        if head.startswith(b"PK\x03\x04"):
            with PackReader(io.FileIO(path,"r")) as reader,zipfile.ZipFile(reader) as z:
                require(len(z.infolist())<=MAX_ENTRIES,"Too many files.")
                for item in z.infolist():
                    mode=item.external_attr>>16
                    require(not item.flag_bits&1 and item.orig_filename==item.filename
                            and stat.S_IFMT(mode) in (0,stat.S_IFREG,stat.S_IFDIR),DENIED)
                    # Some exporters pad a directory name with spaces. Normalize
                    # directory components only, then apply the usual checks for
                    # traversal, empty components, collisions and file types.
                    parts=item.filename.replace("\\","/").split("/")
                    is_dir=item.is_dir() or stat.S_ISDIR(mode)
                    components=[p.rstrip(" ") for p in parts[:-1]]
                    components.append(parts[-1].rstrip(" ") if is_dir else parts[-1])
                    name="/".join(components)
                    if is_dir:
                        valid_name(name.removesuffix("/"))
                        require(not item.file_size,DENIED)
                        continue
                    selected=self.select(name,item.file_size)
                    if selected:
                        with z.open(item) as f:
                            self.copy(selected,f.read)
            return
        require(head.startswith((b"7z\xbc\xaf\x27\x1c",b"Rar!\x1a\x07")),"Expected a ZIP, 7z or RAR archive.")
        read_native(self,path)


def read_native(scanner,path):
    # libarchive's streaming reader never extracts archive paths or calls external helpers.
    dll="archiveint.dll" if os.name=="nt" else C.util.find_library("archive")
    require(dll,"This server can only read ZIP packs.")
    lib=C.CDLL(dll)
    ptr=C.c_void_p
    def fn(name,returns,*args):
        func=getattr(lib,"archive_"+name)
        func.restype=returns
        func.argtypes=args
        return func
    reader=fn("read_new",ptr)()
    require(reader,"Archive reader unavailable.")
    try:
        for fmt in ("7zip","rar","rar5"):
            fn("read_support_format_"+fmt,C.c_int,ptr)(reader)
        if os.name=="nt":
            status=fn("read_open_filename_w",C.c_int,ptr,C.c_wchar_p,C.c_size_t)(reader,str(path),65536)
        else:
            status=fn("read_open_filename",C.c_int,ptr,C.c_char_p,C.c_size_t)(reader,os.fsencode(path),65536)
        require(status==0,"Unsupported or encrypted pack.")
        header=fn("read_next_header",C.c_int,ptr,C.POINTER(ptr))
        data=fn("read_data",C.c_ssize_t,ptr,ptr,C.c_size_t)
        buffer=C.create_string_buffer(BLOCK)
        def read(n):
            count=data(reader,buffer,n)
            require(count>=0,"Damaged or encrypted pack.")
            return buffer.raw[:count]
        for index in range(MAX_ENTRIES+1):
            item=ptr()
            status=header(reader,C.byref(item))
            if status==1:return
            require(status==0 and index<MAX_ENTRIES and item,"Invalid archive entry.")
            kind=fn("entry_filetype",C.c_uint,ptr)(item)
            require(not fn("entry_is_encrypted",C.c_int,ptr)(item) and not fn("entry_hardlink",ptr,ptr)(item),DENIED)
            raw=fn("entry_pathname_utf8",C.c_char_p,ptr)(item)
            require(raw,"Unsupported name in archive.")
            name=raw.decode()
            if stat.S_ISDIR(kind):
                valid_name(name.rstrip("/"))
                continue
            require(stat.S_ISREG(kind),DENIED)
            selected=scanner.select(name,fn("entry_size",C.c_int64,ptr)(item))
            if not selected:
                require(fn("read_data_skip",C.c_int,ptr)(reader)==0,"Cannot skip archive entry.")
                continue
            scanner.copy(selected,read)
            require(not read(1),"Archive size mismatch.")
    finally:
        fn("read_free",C.c_int,ptr)(reader)


def scan(path,folder,uploaded=False,filename=None):
    folder.mkdir(mode=0o700)
    scanner=Scanner(folder)
    try:
        if uploaded:scanner.uploaded_folder(path)
        elif path.is_dir():scanner.directory(path)
        elif filename and PurePosixPath(filename).suffix.lower() in AUDIO|VIDEO:
            scanner.file(filename,path,path.stat().st_size)
        else:scanner.archive(path)
    except ImportProblem:
        raise
    except Exception as exc:
        raise ImportProblem("Could not verify every file. Try an unencrypted ZIP with media and metadata only.") from exc
    return scanner.entries


def duration(path):
    result=subprocess.run(["ffprobe","-v","error","-protocol_whitelist","file",
                           "-format_whitelist","ogg,wav,mp3,flac,aac,mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,mpeg,mpegts",
                           "-show_entries","format=duration","-of","csv=p=0",path],timeout=12,capture_output=True)
    try:
        n=float(result.stdout.strip())
        return n if math.isfinite(n) and n>0 else 0
    except ValueError:
        return 0


def choices(entries):
    # Compilations can bundle player, menu and judge sounds alongside the voice packs.
    playable={k:v for k,v in entries.items() if "packs_voice" in PurePosixPath(k).parts[:-1]
              and v[1].suffix in VIDEO|AUDIO}
    candidates=playable or entries
    videos=[(key,name) for key,(name,path) in candidates.items() if path.suffix in VIDEO]
    if videos and not playable:
        return videos
    scenes={PurePosixPath(key).parent for key,_ in videos}
    return videos+[(key,name) for key,(name,path) in candidates.items()
                   if path.suffix in AUDIO and PurePosixPath(key).parent not in scenes
                   and not PurePosixPath(key).name.startswith("_")]


def sidecar(entries,key):
    stem=PurePosixPath(key)
    text=entries.get(str(stem.with_suffix(".ini"))) or entries.get(str(stem.with_suffix(".txt")))
    if not text:return {}
    contents=text[1].read_text(encoding="utf8").strip()
    if not contents.startswith("[data]"):return {"caption":contents[:600]}
    data=configparser.ConfigParser(interpolation=None,strict=False)
    with contextlib.suppress(configparser.Error):
        data.read_string(contents)
        result={}
        for name,value in data["data"].items():
            # Some exported character lists omit the closing bracket.
            if name in ("dub_characters","dub_timestamps") and value.startswith("[") and not value.endswith("]"):
                value+="]"
            try:
                result[name]=json.loads(value)
            except (ValueError,RecursionError):
                if name not in ("dub_characters","dub_timestamps"):
                    result[name]=value.strip('"')
        cast=result.get("dub_characters")
        if isinstance(cast,str):
            cast=[cast]
        if isinstance(cast,list):
            result["dub_characters"]=[c.strip() if isinstance(c,str) and c.strip() else "Voice" for c in cast]
        else:
            result.pop("dub_characters",None)
        if type(result.get("dub_timestamps")) in (int,float):
            result["dub_timestamps"]=[result["dub_timestamps"]]
        return result
    return {}


def member(entries,key,reference,allowed):
    """A manifest can only point at an already checked sibling or descendant."""
    if not isinstance(reference,str) or not reference:
        return None
    try:
        relative=valid_name(reference)
    except ImportProblem:
        return None
    name=str(PurePosixPath(key).parent/relative.casefold())
    entry=entries.get(name)
    if entry and entry[1].suffix in allowed:
        return entry[1]


def manifest(entries,key):
    if entries[key][1].suffix not in VIDEO:
        return {}
    entry=entries.get(str(PurePosixPath(key).parent/"clip.json"))
    if not entry:
        return {}
    try:
        doc=json.loads(entry[1].read_text(encoding="utf8"))
    except (ValueError,RecursionError):
        return {}
    if not isinstance(doc,dict):
        return {}
    if "video" in doc and member(entries,key,doc["video"],VIDEO)!=entries[key][1]:
        return {}
    # Distinct character IDs can share the same display name. Keep them independently claimable.
    used=set()
    for character in doc.get("characters") or []:
        if not isinstance(character,dict) or not isinstance(character.get("name"),str):
            continue
        base=character["name"].strip()[:24] or "Voice"
        name=base
        number=1
        while name.casefold() in used:
            number+=1
            suffix=" "+str(number)
            name=base[:24-len(suffix)]+suffix
        character["name"]=name
        used.add(name.casefold())
    return doc


def read_lines(doc,add):
    characters=doc.get("characters") or []
    cast={str(c.get("id")):c.get("name") for c in characters if isinstance(c,dict)}
    for cue in doc.get("lines",doc.get("dialogue",[])):
        if not isinstance(cue,dict):
            continue
        speaker=cue.get("character",cue.get("speaker",cue.get("characterId",cue.get("role"))))
        if ("start_ms" in cue and "end_ms" in cue) or ("startMs" in cue and "endMs" in cue):
            try:
                start=float(cue.get("start_ms",cue.get("startMs")))/1000
                end=float(cue.get("end_ms",cue.get("endMs")))/1000
            except (TypeError,ValueError,OverflowError):
                continue
        else:
            start,end=cue.get("start",cue.get("startTime")),cue.get("end",cue.get("endTime"))
        add(start,end,cast.get(str(speaker),speaker),cue.get("text",cue.get("caption","")))


def script(entries,key,seconds,doc=None,*,metadata_only=False):
    if doc is None:
        doc=manifest(entries,key)
    parent=PurePosixPath(key).parent
    lines=[]
    voices=[]
    def add(start,end,name,words,audio=None):
        try:
            start,end=float(start),float(end)
            if math.isfinite(start) and math.isfinite(end) and 0<=start<seconds and min(end,seconds)-start>=(.001 if doc else .1):
                lines.append((start,min(end,seconds),str(name or "Voice")[:24],str(words or "")[:600]))
                if audio:
                    require(len(voices)<MAX_ENTRIES,"Too many voice cues in this pack.")
                    voices.append((audio,start))
        except (ValueError,TypeError,OverflowError):
            pass
    if doc:
        with contextlib.suppress(TypeError,AttributeError):
            read_lines(doc,add)
        if lines:
            return sorted(lines),voices
    if entries[key][1].suffix in AUDIO:
        data=sidecar(entries,key)
        names=data.get("dub_characters") or ["Voice"]
        add(0,seconds,names[0],data.get("caption",""))
    else:
        for k,(_,path) in entries.items():
            if PurePosixPath(k).parent!=parent:continue
            if path.suffix in AUDIO:
                data=sidecar(entries,k)
                stamps=data.get("dub_timestamps")
                if not isinstance(stamps,list) or not stamps:continue
                cast=data.get("dub_characters") or ["Voice"]
                length=1 if metadata_only else duration(path)
                for i,t in enumerate(stamps):
                    if type(t) in (float,int) and 0<=t<seconds:
                        add(t,t+length,cast[min(i,len(cast)-1)],data.get("caption",""),path)
            if path.suffix==".json" and not doc and PurePosixPath(k).name not in ("clip.json","origin.json"):
                with contextlib.suppress(ValueError,AttributeError,TypeError,RecursionError):
                    read_lines(json.loads(path.read_text(encoding="utf8")),add)
    return sorted(lines),voices


def choice_counts(entries,options):
    """Count declared cues without decoding media for every clip in the picker."""
    counts=[]
    for key,_ in options:
        if entries[key][1].suffix in AUDIO:
            counts.append(dict(roleCount=1,lineCount=1))
            continue
        lines,_=script(entries,key,float("inf"),metadata_only=True)
        counts.append(dict(roleCount=len({l[2] for l in lines}),lineCount=len(lines)) if lines else {})
    return counts


def soundtrack(entries,key,doc):
    return (member(entries,key,doc.get("backing_audio"),AUDIO)
            or companion(entries,key,True)
            or member(entries,key,doc.get("room_audio"),AUDIO))


def companion(entries,key,backing=False):
    if not backing:
        image=member(entries,key,sidecar(entries,key).get("image"),IMAGE)
        if image:
            return image
    path=PurePosixPath(key)
    stems=("_backing_track","backing","backing_track","instrumental","no_vocals") if backing else (path.stem,"_pack_filler_image","icon")
    for stem in stems:
        for ext in (AUDIO if backing else IMAGE):
            item=entries.get(str(path.parent/(stem+ext)))
            if item:return item[1]
