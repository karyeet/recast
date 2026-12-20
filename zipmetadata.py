"""Read only the central directory and text sidecars from a remote, ordinary ZIP."""
import contextlib
import http.client
import io
from pathlib import PurePosixPath
import re
import stat
import struct
import time
from urllib.parse import urlsplit
from urllib.request import Request,build_opener
import zipfile
import zlib

import catalog
from catalog import require
import packs

INVALID="Unsupported ZIP metadata."
BUDGET=3*1024**2


class Ranges:
    def __init__(self,url):
        catalog.check_url(url)
        self.url=url
        self.total=None
        self.conn=None
        self.used=0
        self.next=0
        self.deadline=time.monotonic()+180

    def close(self):
        if self.conn:
            self.conn.close()

    def read(self,start,size):
        require(0<size<=BUDGET-self.used and time.monotonic()<self.deadline,INVALID)
        self.used+=size
        time.sleep(max(0,self.next-time.monotonic()))
        self.next=time.monotonic()+.25
        span=f"-{size}" if start is None else f"{start}-{start+size-1}"
        headers={"Range":"bytes="+span,"Accept-Encoding":"identity",
                 "User-Agent":catalog.USER_AGENT}
        if self.conn is None:
            # Resolve the normal GameBanana download redirect once, under the existing allowlist.
            response=build_opener(catalog.SafeRedirects).open(Request(self.url,headers=headers),timeout=12)
            self.url=response.url
            catalog.check_url(self.url)
            u=urlsplit(self.url)
            self.path=u.path+("?"+u.query if u.query else "")
            self.conn=http.client.HTTPSConnection(u.hostname,timeout=12)
        else:
            self.conn.request("GET",self.path,headers=headers)
            response=self.conn.getresponse()
        with response:
            if response.status==429:
                raise catalog.ImportProblem("Archive host requested a pause.",429)
            # Do not consume the body if a CDN ignores Range and offers the whole archive.
            require(response.status==206 and response.headers.get("Content-Encoding","identity")=="identity",INVALID)
            m=re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)",response.headers.get("Content-Range",""))
            require(m,INVALID)
            first,last,total=map(int,m.groups())
            require(last<total and first==(total-size if start is None else start)
                    and last-first+1==size and self.total in (None,total),INVALID)
            self.total=total
            part=response.read(size+1)
            require(len(part)==size,INVALID)
            return part


def directory(remote):
    end=remote.read(None,22)
    sig,disk,other,count,n,size,offset,comment=struct.unpack("<4s4H2LH",end)
    require(sig==b"PK\x05\x06" and disk==other==comment==0 and 0<count==n<=packs.MAX_ENTRIES
            and offset+size+22==remote.total and size<=1024**2,INVALID)
    raw=remote.read(offset,size)
    # zipfile adjusts header offsets for a leading prefix. Restore the omitted bytes.
    with zipfile.ZipFile(io.BytesIO(raw+end)) as z:
        members=z.infolist()
        require(len(members)==n,INVALID)
        for entry in members:
            entry.header_offset+=offset
            require(0<=entry.header_offset<offset,INVALID)
    return offset,members


def text_member(remote,entry,boundary):
    require(entry.compress_type in (0,8) and not entry.flag_bits&1 and
            0<entry.file_size<=256*1024 and entry.compress_size<=256*1024,INVALID)
    raw=entry.filename.encode("utf8" if entry.flag_bits&2048 else "cp437")
    offset=entry.header_offset
    size=30+len(raw)+entry.compress_size
    require(offset+size<=boundary,INVALID)
    part=remote.read(offset,size)
    namelen,extra=struct.unpack_from("<HH",part,26)
    require(part[:4]==b"PK\x03\x04" and namelen==len(raw) and part[30:30+namelen]==raw
            and offset+size+extra<=boundary and extra<=4096,INVALID)
    if extra:
        part+=remote.read(offset+size,extra)
    data=part[30+namelen+extra:]
    if entry.compress_type==8:
        decoder=zlib.decompressobj(-15)
        data=decoder.decompress(data,entry.file_size+1)
        require(decoder.eof and not decoder.unused_data,INVALID)
    require(len(data)==entry.file_size and zlib.crc32(data)==entry.CRC,INVALID)
    return data


def counts(url,folder):
    with contextlib.closing(Ranges(url)) as remote:
        stop,members=directory(remote)
        scanner=packs.Scanner(folder)
        texts={}
        for entry in members:
            if entry.is_dir():
                continue
            require(stat.S_IFMT(entry.external_attr>>16) in (0,stat.S_IFREG)
                    and entry.filename==entry.orig_filename and not entry.flag_bits&1,INVALID)
            selected=scanner.select(entry.filename,entry.file_size)
            if not selected:
                continue
            name,_,ext=selected
            key=name.casefold()
            if ext in packs.AUDIO|packs.VIDEO:
                # The script reader only uses media names in metadata_only mode.
                scanner.entries[key]=(name,folder/(str(scanner.count)+ext))
            elif ext in {".txt",".ini",".json"} and entry.file_size:
                require(key not in texts,INVALID)
                texts[key]=(entry,selected,scanner.count)
        options=packs.choices(scanner.entries)
        require(options,INVALID)
        parents={PurePosixPath(k).parent for k,_ in options if scanner.entries[k][1].suffix in packs.VIDEO}
        wanted=set()
        for key,(_,path) in scanner.entries.items():
            p=PurePosixPath(key)
            if path.suffix in packs.AUDIO and p.parent in parents:
                for ext in (".ini",".txt"):
                    match=str(p.with_suffix(ext))
                    if match in texts:
                        wanted.add(match)
                        break
        for key in texts:
            p=PurePosixPath(key)
            if p.parent in parents and p.suffix==".json" and p.name!="origin.json":
                wanted.add(key)
        require(len(wanted)<=256 and sum(texts[k][0].file_size for k in wanted)<=BUDGET,INVALID)
        for key in sorted(wanted):
            entry,selected,scanner.count=texts[key]
            data=text_member(remote,entry,stop)
            scanner.copy(selected,io.BytesIO(data).read)
        return packs.choice_counts(scanner.entries,options)
