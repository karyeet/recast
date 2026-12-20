"""Single-process room coordinator and media server."""
import argparse
from array import array
import contextlib
import json
import ipaddress
import mimetypes
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
import wave
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from http.cookies import CookieError, SimpleCookie
from pathlib import Path
from branding import GAME_NAME, PRODUCT, render_page
import speech
import accounts
import catalog
import clipcounts
import duboff
import packs

PUBLIC = Path(__file__).resolve().parent / "public"
INDEX = PUBLIC / "index.html"
HOME_PAGE = render_page(INDEX.read_text(encoding="utf-8"))
EDITOR_INDEX = PUBLIC / "editor.html"
EDITOR_PAGE = render_page(EDITOR_INDEX.read_text(encoding="utf-8"))
LOCK = threading.RLock()
ENCODERS = threading.BoundedSemaphore(3)
PACK_IMPORTS = threading.BoundedSemaphore(2)
MEDIA_UPLOADS = threading.BoundedSemaphore(6)
CATALOG_SEARCHES = threading.BoundedSemaphore(6)
VIDEO_DOWNLOADS = threading.BoundedSemaphore(2)
ROOMS = {}
DRAFTS = {}
FILES = {}
EXAMPLE = speech.DEMO
ANALYZER = threading.BoundedSemaphore(1)
MAX_UPLOAD = 20 * 1024**3
UPLOAD_RESERVE = 1024**3
UPLOAD_LOCK = threading.Lock()
PENDING_UPLOAD_BYTES = 0
ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
WORK = None
PENDING_REMOVALS = set()
REMOVAL_LOCK = threading.Lock()


def discard_temporary(path):
    # A browser may still be streaming the old clip when a Windows lobby closes.
    try:
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink(missing_ok=True)
    except OSError:
        with REMOVAL_LOCK:
            PENDING_REMOVALS.add(path)


def retry_removals():
    with REMOVAL_LOCK:
        pending=PENDING_REMOVALS.copy()
        PENDING_REMOVALS.clear()
    for path in pending:
        discard_temporary(path)


@contextlib.contextmanager
def scratch(parent):
    folder = Path(parent) / token()
    folder.mkdir(parents=True, mode=0o777 if os.name == "nt" else 0o700)
    try:
        yield folder
    finally:
        discard_temporary(folder)


class Problem(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def check(condition, message, status=400):
    if not condition:
        raise Problem(message, status)


def label(value):
    check(isinstance(value, str) and 0 < len(value.strip()) <= 24, "Use 1–24 characters.")
    return " ".join(value.split())


def number(value, low, high):
    try:
        result = float(value)
    except (TypeError, ValueError):
        raise Problem("Enter a valid time.")
    check(low <= result <= high, f"Choose a value between {low} and {high}.")
    return result


@contextlib.contextmanager
def capacity(slots):
    if not slots.acquire(blocking=False):
        raise Problem("Server busy. Please try again shortly.",503)
    try:
        yield
    finally:
        slots.release()


def token():
    return secrets.token_urlsafe(18)


def ffmpeg(*args, timeout=10800, on_line=None):
    with ENCODERS:
        try:
            cmd=["ffmpeg","-hide_banner","-nostdin","-loglevel","error","-y"]
            if on_line:
                code=speech.stream([*cmd,"-nostats","-progress","pipe:1",*args],on_line,timeout)
            else:
                code=subprocess.run([*cmd,*map(str,args)],capture_output=True,timeout=timeout).returncode
        except subprocess.TimeoutExpired:
            raise Problem("Processing timed out. Try a shorter clip.")
        if code:
            print("Media processing exited",code)
            raise Problem("Couldn’t read this media. Try another file or record again.")


def source(path):
    return ["-protocol_whitelist", "file", "-max_pixels", 8192*8192, "-format_whitelist",
            "matroska,webm,mov,mp4,m4a,3gp,3g2,mj2,avi,mpeg,mpegts,ogg,wav,mp3,flac,aac", "-i", path]


def selection(data):
    height=data.get("height",720)
    check(height in (360,720),"Choose 360p or 720p.")
    if data.get("duration") is None:
        return 0,None,int(height)
    return number(data.get("offset",0),0,86400),number(data["duration"],.25,86400),int(height)


def prepare_clip(path, start, duration, out, height=720, pad_end=False, reference=None, on_line=None):
    trim=[] if duration is None else ["-t",duration]
    hold=",tpad=stop_mode=clone:stop_duration=1" if pad_end else ""
    extra=source(reference) if reference else []
    ffmpeg("-ss", start, *source(path), *extra, *trim, "-map", "0:v:0", "-map", "1:a:0" if reference else "0:a:0?",
           "-vf", f"scale=w='min({height*16//9},iw)':h='min({height},ih)':force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1"+hold,
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-ac", "2", "-movflags", "+faststart", out,on_line=on_line)
    info = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                           "stream=duration", "-of", "csv=p=0", out], capture_output=True, timeout=20)
    return number(info.stdout.strip().split(b",")[0], 0.25, duration + 1 if duration else float("inf"))


def waveform(path,on_line=None):
    if not subprocess.check_output(["ffprobe","-v","error","-select_streams","a:0","-show_entries",
                                    "stream=index","-of","csv=p=0",path]).strip():
        return []
    with contextlib.suppress(Problem):
        ffmpeg("-i",path,"-vn","-ar",16000,"-ac",1,path.parent/"speech.wav",on_line=on_line)
        return speech.peaks(path.parent)
    return []


def prepare_take(path, offset, duration, out):
    # Align microphone capture with the first playing frame and pad early stops.
    delay=max(0,round(-offset*1000))
    check(delay<duration*1000,"The recording missed this line. Please record again.")
    # Check the trimmed stream before padding. A silent performance is valid,
    # but a recording with no frames left must not mark the line as complete.
    filters = (f"[0:a:0]atrim=start={max(offset,0):.6f},asetpts=PTS-STARTPTS,asplit[check][voice];"
               f"[voice]adelay={delay}:all=1,highpass=f=75,"
               f"dynaudnorm=f=150:g=5:m=6:p=0.8,apad=whole_dur={duration}[take]")
    ffmpeg("-abort_on","empty_output_stream",*source(path),"-filter_complex",filters,
           "-map","[check]","-t","0.05","-f","null","-",
           "-map","[take]","-t",duration,"-ac",1,"-ar","48000",out)


def timeline(path,takes):
    # One seekable mono PCM timeline keeps the number of open files constant.
    with path.open("w+b") as dest:
        end=0
        for take,start in sorted(takes,key=lambda t:t[1]):
            with wave.open(str(take),"rb") as wav:
                pos=round(start*48000)*2
                while chunk:=wav.readframes(48000):
                    dest.seek(pos)
                    if pos<end:
                        prior=array("h",dest.read(len(chunk)))
                        samples=array("h",chunk)
                        for i,v in enumerate(prior):
                            samples[i]=max(-32768,min(32767,samples[i]+v))
                        chunk=samples.tobytes()
                        dest.seek(pos)
                    dest.write(chunk)
                    pos+=len(chunk)
                    end=max(pos,end)


def mix(room, rev, clip, takes):
    out = room.folder / (token() + ".mp4")
    try:
        with scratch(WORK) as folder:
            pcm=folder/"mix.pcm"
            timeline(pcm,takes)
            limiter="alimiter=limit=0.94:latency=1,apad"
            music=[]
            audio=["-map","1:a:0","-af",limiter]
            if clip.get("backing"):
                music=["-i",room.folder/clip["backing"]]
                audio=["-filter_complex",
                       "[2:a]volume=0.65[music];[1:a][music]amix=inputs=2:normalize=0,"+limiter+"[mix]","-map","[mix]"]
            ffmpeg("-i", room.folder/clip["file"], "-f","s16le","-ar",48000,"-ac",1,"-i",pcm,
                   *music,"-map","0:v:0","-c:v","copy",*audio,"-t",clip["duration"],
                   "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", out)
        with LOCK:
            if room.rev == rev and room.phase == "mixing":
                accounts.save(out,room.contributors|{p["user"] for p in room.players.values()},
                              clip,room.round_id,credits=list(room.credits.values()))
                room.publish(out)
                room.mix = out.name
                room.phase = "ready"
                return
    except Exception as exc:
        print("Mix error",type(exc).__name__)
        with LOCK:
            if room.rev == rev and room.phase == "mixing":
                room.phase = "error"
    out.unlink(missing_ok=True)


def role(name):
    return dict(id=token(), name=name, owner=None, done=False, lines=[])


def line(start,end,text):
    return dict(id=token(),start=round(start,3),end=round(end,3),text=text,done=False)


def analyze_room(room,count):
    try:
        with ANALYZER, scratch(WORK) as folder:
            source = room.folder / room.clip.get("file","")
            result = speech.analyze(room.clip,folder,source,count,room.report)
        with LOCK:
            room.apply_lines(result)
    except Exception as exc:
        print("Analysis failed",type(exc).__name__)
        room.analysis_error = "Couldn’t detect dialogue. Upload a file with audio or add lines manually."
    finally:
        room.finish_job()


def import_youtube(room, video, start, duration, height):
    try:
        with capacity(VIDEO_DOWNLOADS),scratch(WORK) as folder:
            path,title=speech.download(video,folder,height,room.report)
            out=folder/(token()+".mp4")
            room.report("Reading video duration")
            length=packs.duration(path)
            target=min(duration or length,length-start) if length>start else duration
            update=speech.media_progress(room.report,"Converting video",target)
            seconds=prepare_clip(path,start,duration,out,height,on_line=update)
            peaks=waveform(out,speech.media_progress(room.report,"Preparing audio",seconds))
            room.report("Finishing import")
            with LOCK:
                if room.folder.is_dir():
                    room.set_clip(dict(kind="file",video=video,name=title,sourceStart=start,
                                       duration=seconds,height=height),out)
                    room.peaks=peaks
                    if video==EXAMPLE:
                        room.example_lines(start,seconds)
    except Exception as exc:
        print("YouTube import error",type(exc).__name__)
        room.analysis_error="Could not import this video. Check availability or upload a file you can use."
    finally:
        room.finish_job()


def prepare_portraits(entries,choice,doc,roles,folder):
    characters=doc.get("characters")
    if not isinstance(characters,list):
        return
    by_name={c["name"][:24]:c for c in characters if isinstance(c,dict) and isinstance(c.get("name"),str)}
    for name,target in roles.items():
        character=by_name.get(name,{})
        image=packs.member(entries,choice,character.get("portrait"),{".png",".jpg",".jpeg"})
        if not image or image.stat().st_size>8*1024**2:
            continue
        # Publish only a newly encoded thumbnail, never the uploaded bytes or filename.
        with image.open("rb") as src:
            header=src.read(24)
        png=image.suffix==".png"
        if png and (header[12:16]!=b"IHDR" or any(not 0<int.from_bytes(header[i:i+4],"big")<=4096 for i in (16,20))):
            continue
        thumbnail=folder/(token()+".png")
        try:
            ffmpeg("-protocol_whitelist","file","-f","png_pipe" if png else "mjpeg","-max_pixels",4096**2,"-i",image,
                   "-map_metadata",-1,"-frames:v",1,"-vf","scale=96:96:force_original_aspect_ratio=increase,crop=96:96",
                   "-c:v","png","-threads",1,"-update",1,thumbnail,timeout=10)
        except Problem:
            continue
        if thumbnail.is_file():
            target["portrait"]=thumbnail.name
            color=character.get("color")
            if isinstance(color,str) and re.fullmatch("#[a-fA-F0-9]{6}",color):
                target["color"]=color


def restore_reference(path,seconds,voices,music):
    """Rebuild silent pack previews without adding the guide to the final backing."""
    inputs=[]
    if voices:
        decoded={}
        for audio,start in voices:
            if audio not in decoded:
                wav=path.parent/("guide-"+token()+".wav")
                ffmpeg(*source(audio),"-vn","-t",seconds,"-ac",1,"-ar",48000,"-c:a","pcm_s16le",wav)
                decoded[audio]=wav
        pcm=path.parent/"guide.pcm"
        timeline(pcm,[(decoded[audio],start) for audio,start in voices])
        inputs.extend(["-f","s16le","-ar",48000,"-ac",1,"-i",pcm])
    if music:
        inputs.extend(["-i",music])
    audio=["-map","1:a:0","-af","apad"]
    if voices and music:
        audio=["-filter_complex","[1:a][2:a]amix=inputs=2:normalize=0,alimiter=limit=0.97:latency=1,apad[guide]",
               "-map","[guide]"]
    out=path.with_suffix(".guide.mp4")
    ffmpeg("-i",path,*inputs,"-map","0:v:0","-c:v","copy",*audio,"-t",seconds,
           "-ac",2,"-c:a","aac","-b:a","160k","-movflags","+faststart",out)
    out.replace(path)


def prepare_pack(entries,choice,title,folder):
    original=entries[choice][1]
    doc=packs.manifest(entries,choice)
    path=folder/(token()+".mp4")
    audio_only=original.suffix in packs.AUDIO
    if audio_only:
        image=packs.companion(entries,choice)
        visual=["-f","lavfi","-i","color=c=0x19102d:s=960x540:r=12"]
        if image:
            visual=["-loop",1,"-framerate",12,"-protocol_whitelist","file","-max_pixels",4096**2,
                    "-format_whitelist","png_pipe,jpeg_pipe,webp_pipe,gif,bmp_pipe,image2","-i",image]
        seconds=packs.duration(original)
        check(.1<=seconds<=1800,"Invalid voice clip duration.")
        ffmpeg(*visual,*source(original),"-map","0:v:0","-map","1:a:0","-t",seconds,
               "-vf","scale=960:540:force_original_aspect_ratio=decrease,pad=960:540:(ow-iw)/2:(oh-ih)/2,setsar=1",
               "-c:v","libx264","-pix_fmt","yuv420p","-c:a","aac","-movflags","+faststart",path)
    else:
        # A WebM may run out of video frames just before the last line ends.
        # Only extend to the actual media length, never an arbitrary metadata duration.
        duration=None
        if type(doc.get("duration_ms")) in (int,float):
            actual=packs.duration(original)
            if actual>=.25 and abs(actual*1000-doc["duration_ms"])<=1000:
                duration=actual
        reference=packs.member(entries,choice,doc.get("original_audio"),packs.AUDIO)
        if reference and type(doc.get("duration_ms")) in (int,float) and duration is not None:
            duration=max(duration,doc["duration_ms"]/1000)
        seconds=prepare_clip(original,0,duration,path,pad_end=duration is not None,reference=reference)
    if isinstance(doc.get("title"),str) and doc["title"].strip():
        title=" ".join(doc["title"].split())
    lines,voices=packs.script(entries,choice,seconds,doc)
    names=list(dict.fromkeys(name for _,_,name,_ in lines))
    check(len(names)<=64,"This clip exceeds 64 roles. Choose a smaller scene.")
    roles={name:role(name) for name in names}
    for start,end,name,words in lines:
        roles[name]["lines"].append(line(start,end,words))
    prepare_portraits(entries,choice,doc,roles,folder)
    backing=None if audio_only else packs.soundtrack(entries,choice,doc)
    music=None
    if backing:
        music=folder/(token()+".m4a")
        ffmpeg(*source(backing),"-vn","-t",seconds,"-ac",2,"-c:a","aac",music)
    peaks=waveform(path)
    if (voices or music) and not any(peaks):
        restore_reference(path,seconds,voices,music)
        peaks=waveform(path)
    clip=dict(kind="file",name=title[:90],duration=seconds,pack=True,packLines=len(lines))
    return clip,path,music,list(roles.values()),peaks


class ClipWorkspace:
    """Private draft or shared clip. No players, invitations or game state required."""
    def __init__(self):
        self.folder=Path(WORK)/token()
        self.folder.mkdir(mode=0o700)
        self.roles=[]
        self.clip=None
        self.rev=self.script_version=0
        self.last=time.time()
        self.busy=False
        self.staged=None
        self.analysis_error=None
        self.peaks=[]
        self.progress={}
        self.job_started=None

    def start_job(self,kind,label):
        self.busy=kind
        self.job_started=time.monotonic()
        self.analysis_error=None
        self.report(label)

    def report(self,label,percent=None,*,detail="",lane="main"):
        # Only publish our own stage names and numeric measurements, never tool output.
        with LOCK:
            if lane=="main":
                self.progress.clear()
            else:
                self.progress.pop("main",None)
            value=None if percent is None else max(0,min(100,int(percent)))
            self.progress[lane]=dict(label=label,percent=value,detail=detail)

    def finish_job(self):
        with LOCK:
            self.busy=False
            self.progress.clear()
            self.job_started=None

    def example(self):
        source=speech.TOOLS/"sample-720.mp4"
        preset=speech.TOOLS/"sample-lines.json"
        if not source.exists() or not preset.exists():
            return
        data=json.loads(preset.read_text(encoding="utf8"))
        path=Path(WORK)/(token()+".mp4")
        try:
            os.link(source,path)
        except OSError:
            shutil.copyfile(source,path)
        self.set_clip(dict(kind="file",video=EXAMPLE,name="YouTube example",height=720,
                           sourceStart=0,duration=data["duration"]),path)
        self.apply_lines(data)

    def example_lines(self,start,duration):
        preset=speech.TOOLS/"sample-lines.json"
        if preset.exists():
            data=json.loads(preset.read_text(encoding="utf8"))
            data["lines"]=[[n,max(0,a-start),min(duration,b-start),t] for n,a,b,t in data["lines"]
                           if min(duration,b-start)-max(0,a-start)>=.25]
            data["peaks"]=self.peaks
            self.apply_lines(data)

    def apply_lines(self,result):
        groups = {}
        for speaker,start,end,text in result["lines"]:
            if speaker not in groups:
                check(len(groups)<16,"Too many voices.")
                names=result.get("names",[])
                groups[speaker]=role(names[speaker] if speaker<len(names) else "Voice "+str(len(groups)+1))
            groups[speaker]["lines"].append(line(start,end,text))
        self.analysis_error=None
        self.clip.pop("packLines",None)
        self.roles=list(groups.values())
        self.script_version+=1
        self.peaks=result["peaks"]
        self.rev+=1

    def publish(self, path):
        FILES[path.name] = path

    def discard_stage(self):
        if self.staged:
            discard_temporary(self.staged["path"])
            self.staged=None

    def reset(self, keep_clip=True):
        self.discard_stage()
        self.rev += 1
        self.script_version+=1
        for r in self.roles:
            r["done"] = False
            for item in r["lines"]:
                item["done"]=False
        keep=set()
        if keep_clip and self.clip:
            keep.update((self.clip.get("file"),self.clip.get("backing")))
            keep.update(r.get("portrait") for r in self.roles)
        for file in list(self.folder.iterdir()):
            if file.name in keep:
                continue
            FILES.pop(file.name, None)
            discard_temporary(file)
        if not keep_clip:
            self.roles = []
            self.clip = None
            self.peaks = []
            self.analysis_error=None

    def set_clip(self, clip, path=None, names=()):
        self.reset(False)
        if path:
            dst = self.folder / path.name
            path.replace(dst)
            self.publish(dst)
            clip["file"] = dst.name
        self.clip = clip
        self.roles = [role(n) for n in names]

    def find(self, data):
        target = next((r for r in self.roles if r["id"] == data.get("role")), None)
        check(target, "That role is no longer available.")
        return target

    def edit(self,op,data):
        if op == "demo" and (speech.TOOLS/"sample-720.mp4").exists() and (speech.TOOLS/"sample-lines.json").exists():
            self.example()
        elif op in ("youtube","demo"):
            video = data.get("video") if op=="youtube" else EXAMPLE
            check(isinstance(video, str) and re.fullmatch(r"[a-zA-Z0-9_-]{11}", video),
                  "Check the YouTube link.")
            settings=selection(data)
            self.start_job("download","Checking YouTube video")
            threading.Thread(target=import_youtube,args=(self,video,*settings),daemon=True).start()
        elif op=="analyze":
            check(self.clip,"Choose a video first.")
            count=int(number(data.get("count",0),0,16))
            self.reset()
            self.start_job("analysis","Waiting for dialogue detection")
            threading.Thread(target=analyze_room,args=(self,count),daemon=True).start()
        elif op in ("line","unline"):
            target=self.find(data)
            prior=next(((r,x) for r in self.roles for x in r["lines"] if x["id"]==data.get("line")),None)
            check(prior or not data.get("line"),"Line not found.")
            if op=="line":
                start=number(data.get("start"),0,self.clip["duration"])
                end=number(data.get("end"),start+.25,self.clip["duration"])
                text=data.get("text","")
                check(isinstance(text,str) and len(text)<=600,"Use up to 600 characters.")
                target["lines"].append(line(start,end,text.strip()))
                target["lines"].sort(key=lambda x:x["start"])
            if prior:
                prior[0]["lines"].remove(prior[1])
            self.analysis_error=None
        elif op == "rename":
            item = self.find(data)
            name = label(data.get("name"))
            check(not any(r != item and r["name"].casefold()==name.casefold() for r in self.roles),
                  "That role already exists.")
            item["name"] = name
        elif op == "add":
            name = label(data.get("name"))
            check(self.clip and len(self.roles)<64, "Choose a clip first. Up to 64 roles.")
            check(not any(r["name"].casefold()==name.casefold() for r in self.roles),
                  "That role already exists.")
            self.roles.append(role(name))
        elif op=="delete":
            item=self.find(data)
            check(not item["done"],"This role already has a take.")
            self.roles.remove(item)
        else:
            raise Problem("Unknown editor action.",404)
        self.script_version+=1

    def write_pack(self,path):
        # Only include media generated by the server. Original archive entries
        # and user-provided names never become paths in a new pack.
        check(self.clip and self.roles and all(r["lines"] for r in self.roles),
              "Give every role at least one line before exporting.")
        files={"clip.mp4":self.clip["file"]}
        doc=dict(title=self.clip["name"],video="clip.mp4",duration_ms=round(self.clip["duration"]*1000),
                 characters=[],lines=[])
        if self.clip.get("backing"):
            files["backing.m4a"]=self.clip["backing"]
            doc["backing_audio"]="backing.m4a"
        for i,r in enumerate(self.roles):
            cast=dict(id=r["id"],name=r["name"])
            if r.get("color"):
                cast["color"]=r["color"]
            if r.get("portrait"):
                cast["portrait"]=f"portraits/{i}.png"
                files[cast["portrait"]]=r["portrait"]
            doc["characters"].append(cast)
            for cue in r["lines"]:
                doc["lines"].append(dict(character=r["id"],start_ms=round(cue["start"]*1000),
                                         end_ms=round(cue["end"]*1000),text=cue["text"]))
        manifest=json.dumps(doc,ensure_ascii=False).encode()
        check(len(manifest)<=8*1024**2,"This script exceeds the pack metadata limit.")
        check(sum((self.folder/n).stat().st_size for n in files.values())+len(manifest)<=catalog.MAX_PACK,
              "Packs must fit in 1 GiB. Try importing at 360p or trimming the clip.")
        with zipfile.ZipFile(path,"w") as archive:
            archive.writestr("clip.json",manifest)
            for name,media in files.items():
                archive.write(self.folder/media,name)
        check(path.stat().st_size<=catalog.MAX_PACK,"Packs must fit in 1 GiB.")

    def snapshot(self,known=None):
        result=dict(clip=self.clip,rev=self.rev,busy=self.busy,scriptVersion=self.script_version,
                    analysisError=self.analysis_error,now=time.time(),progress=None)
        if self.job_started is not None:
            result["progress"]=dict(elapsed=int(time.monotonic()-self.job_started),steps=list(self.progress.values()))
        if not known or known.get("rev")!=self.rev or known.get("scriptVersion")!=self.script_version:
            result["roles"]=self.roles
        return result


def lobby_suggestions(previous=None):
    """Pick once per lobby, from local indexes only, before taking the room lock."""
    candidates=[]
    for source in (duboff.SOURCE,catalog.VP):
        try:
            rows=catalog.search(dict(source=source,localOnly=True))["items"]
        except (OSError,ValueError,KeyError,TypeError,AttributeError,catalog.ImportProblem):
            continue  # One unreadable index should not prevent creating a lobby.
        for row in rows:
            if source==duboff.SOURCE and not row.get("cached"):
                continue
            if row.get("perClip") or not all(type(row.get(k)) is int and row[k]>0 for k in ("roleCount","lineCount")):
                continue
            if not isinstance(row.get("title"),str) or not row["title"].strip():
                continue
            candidates.append(row)
    secrets.SystemRandom().shuffle(candidates)
    candidates.sort(key=lambda row:row["roleCount"]==1)
    picks={}
    for row in candidates:
        title=" ".join(row["title"].casefold().split())
        if previous and (title==" ".join(previous["name"].casefold().split()) or
                         (row["source"],row["id"])==previous.get("catalogItem")):
            continue
        if title not in picks:
            picks[title]={k:row[k] for k in ("source","id","title","preview","roleCount","lineCount") if k in row}
            if len(picks)==4:
                break
    return list(picks.values())


class Room(ClipWorkspace):
    def __init__(self, code, suggestions):
        super().__init__()
        self.code = code
        self.players = {}
        self.suggestions = {}
        self.open_vote()
        self.host = None
        self.phase = "lobby"
        self.takes = {}
        self.contributors=set()
        self.credits={}
        self.round_id=token()
        self.mix = self.start = None
        for item in suggestions:
            self.add_option(item,None)

    def reset(self,keep_clip=True):
        super().reset(keep_clip)
        if keep_clip:
            self.suggestions.clear()
            self.open_vote()
            for r in self.roles:
                r["owner"]=None
        else:
            self.votes={p:v for p,v in self.votes.items() if v!="current"}
        self.phase = "lobby"
        self.start = self.mix = None
        self.takes.clear()
        self.contributors.clear()
        self.credits.clear()
        self.round_id=token()
        for p in self.players.values():
            p["ready"] = False

    def open_vote(self):
        self.random_votes=set()
        self.shuffle_count=0
        self.selecting=True
        self.votes={}
        self.winner=None
        self.import_failed=False
        self.discard_stage()

    def ballot(self):
        items=[item for item in self.suggestions.values() if item["by"]]
        if self.clip and self.roles and all(r["lines"] for r in self.roles):
            items.append(dict(option="current",title=self.clip["name"],duration=self.clip["duration"],
                              roleCount=len(self.roles),lineCount=sum(len(r["lines"]) for r in self.roles)))
        items.extend(item for item in self.suggestions.values() if not item["by"])
        return items

    def leaders(self):
        if not self.players or len(self.votes)!=len(self.players):
            return []
        counts={}
        for option in self.votes.values():
            counts[option]=counts.get(option,0)+1
        top=max(counts.values())
        return [option for option,total in counts.items() if total==top]

    def voting(self, data):
        check(self.phase=="lobby" and self.selecting and not self.winner and not self.busy
              and data.get("rev")==self.rev, "Voting is no longer open.")
        check(not self.leaders(),"The host must break the tie.")

    def suggest(self,key,data,item):
        self.voting(data)
        identity=lambda x:(x["source"],x["id"],x.get("file"))
        if any(identity(x)==identity(item) for x in self.suggestions.values()):
            return
        check(len(self.suggestions)<24,"The shortlist is full. Remove a clip first.")
        self.add_option(item,self.players[key]["id"])

    def add_option(self,item,player):
        option=token()
        self.suggestions[option]=dict(item,option=option,by=player)

    def resolve_votes(self, tie=None):
        if not self.selecting or self.busy or self.winner:
            return
        leaders=self.leaders()
        if tie is not None:
            check(len(leaders)>1 and tie in leaders,"Pick one of the tied clips.")
        elif len(leaders)!=1:
            return
        option=tie or leaders[0]
        self.discard_stage()
        if option=="current":
            self.selecting=False
            return
        self.winner=option
        self.prepare_winner()

    def prepare_winner(self):
        self.busy="pack"
        self.import_failed=False
        threading.Thread(target=import_winner,args=(self,self.rev,self.winner),daemon=True).start()

    def join(self, data, user=None):
        check(self.phase == "lobby", "This round is underway. Join when the lobby reopens.")
        check(len(self.players) < 12, "This lobby is full.")
        name = label(data.get("name"))
        check(all(p["name"].casefold() != name.casefold() for p in self.players.values()),
              "That name is taken. Try another.")
        key = token()
        p = dict(id=token(), name=name, avatar=int(number(data.get("avatar", 0), 0, 7)),
                 seen=time.time(), ready=False, user=user)
        self.players[key] = p
        if not self.host:
            self.host = p["id"]
        return {"key": key, "code": self.code, "me": p["id"]}

    def state(self,known=None):
        now = time.time()
        if self.phase == "playing" and now > self.start + self.clip["duration"] + 0.25:
            self.phase = "finished"
        players = [dict(id=p["id"], name=p["name"], avatar=p["avatar"], ready=p["ready"],
                        online=now - p["seen"] < 20) for p in self.players.values()]
        result=dict(players=players, host=self.host, clip=self.clip, rev=self.rev,
                    phase=self.phase, mix=self.mix, start=self.start, busy=self.busy,
                    scriptVersion=self.script_version,analysisError=self.analysis_error,now=now)
        result["selecting"]=self.selecting
        if self.phase=="lobby" and not self.selecting:
            result.update(randomVotes=sorted(self.random_votes),shuffleCount=self.shuffle_count,
                          canShuffle=bool(self.roles) and not self.takes)
        if self.selecting:
            result.update(options=self.ballot(),votes=self.votes.copy(),winner=self.winner,
                          tied=self.leaders() if not self.winner else [],importFailed=self.import_failed)
            if self.winner and self.staged:
                result["choiceStage"]=self.staged["menu"]
        if not known or known.get("rev")!=self.rev:
            result["peaks"]=self.peaks
            result["roles"]=self.roles
        elif known.get("scriptVersion")!=self.script_version:
            result["roles"]=self.roles
        return result

    def remove(self, key):
        user = self.players.pop(key)["id"]
        for r in self.roles:
            if r["owner"] == user:
                r["owner"] = None
        if user == self.host:
            self.host = max(self.players.values(), key=lambda p: p["seen"])["id"] if self.players else None
        self.random_votes.discard(user)
        self.check_shuffle()
        self.votes.pop(user,None)
        self.resolve_votes()
        self.check_ready()

    def check_shuffle(self):
        if len(self.random_votes)*2<=len(self.players):
            return
        # Shuffle copies to preserve the script and the order shown in the role list.
        players=[p["id"] for p in self.players.values()]
        roles=self.roles.copy()
        rng=secrets.SystemRandom()
        rng.shuffle(players)
        rng.shuffle(roles)
        # Largest roles first. Randomize ties without splitting any character.
        loads=dict.fromkeys(players,0)
        roles.sort(key=lambda role:len(role["lines"]),reverse=True)
        for role in roles:
            owner=min(players,key=loads.get)
            role["owner"]=owner
            loads[owner]+=len(role["lines"])
        self.random_votes.clear()
        self.shuffle_count+=1

    def check_ready(self):
        if self.phase == "ready" and all(p["ready"] for p in self.players.values()):
            self.phase = "playing"
            self.start = time.time() + 2

    def begin_mix(self):
        self.phase = "mixing"
        threading.Thread(target=mix, args=(self, self.rev, self.clip, list(self.takes.values())),
                         daemon=True).start()

    def action(self, key, op, data, suggestions=()):
        p = self.players[key]
        me = p["id"]
        if op == "state":
            return
        self.script_version+=1
        if op == "leave":
            self.remove(key)
            return
        if op == "takeover":
            check(all(q["id"] != self.host or time.time()-q["seen"] >= 20 for q in self.players.values()),
                  "The host is connected.")
            self.host = me
            return
        if op not in ("claim", "pickup", "ready", "vote", "withdraw", "random-vote"):
            check(me == self.host, "Only the host can do that.", 403)
        check(not self.busy, "The host is importing a clip.")
        check(data.get("rev") == self.rev, "The round changed. Try again.")
        if op == "reset":
            self.reset()
            for item in suggestions:
                self.add_option(item,None)
        elif op == "pickup":
            check(self.phase=="recording","This recording has ended.")
            role=self.find(data)
            check(not role["done"] and not role["owner"],"That role is no longer open.")
            role["owner"]=me
        elif op == "kick":
            other = next((k for k,q in self.players.items() if q["id"] == data.get("id")), None)
            check(other and other != key, "Player unavailable.")
            self.remove(other)
        elif op == "retry" and self.phase == "error":
            self.begin_mix()
        elif op == "ready" and self.phase == "ready":
            p["ready"] = True
            self.check_ready()
        elif op == "replay" and self.phase == "finished":
            self.phase = "ready"
            self.start = None
            for q in self.players.values():
                q["ready"] = False
        else:
            check(self.phase == "lobby", "The lobby has changed.")
            if op in ("vote","withdraw"):
                self.voting(data)
                option=data.get("option")
                check(any(x["option"]==option for x in self.ballot()),"This clip is no longer available.")
                if op=="vote":
                    self.votes[me]=option
                    self.resolve_votes()
                else:
                    check(option!="current" and (me==self.host or self.suggestions[option]["by"]==me),
                          "Only the host or the person who added this clip can remove it.",403)
                    del self.suggestions[option]
                    self.votes={p:v for p,v in self.votes.items() if v!=option}
            elif op=="break-tie":
                check(self.selecting and not self.winner and data.get("option"),"No tie to break.")
                self.resolve_votes(data["option"])
            elif op=="revote":
                check(not self.takes,"Reset the round to clear recorded takes first.")
                self.open_vote()
                self.rev+=1
                for r in self.roles:
                    r["owner"]=None
            elif op=="retry-pack":
                check(self.winner and self.import_failed,"No failed import to retry.")
                self.prepare_winner()
            elif op in ("claim","random-vote"):
                check(not self.selecting,"Vote for a clip first.")
                check(data.get("shuffleCount",0)==self.shuffle_count,"The roles were shuffled. Check your assignment.")
                if op=="random-vote":
                    check(self.roles and not self.takes,"Roles cannot be shuffled after takes are kept.")
                    check(isinstance(data.get("enabled"),bool),"Choose whether to vote for random roles.")
                    if data["enabled"]:
                        self.random_votes.add(me)
                        self.check_shuffle()
                    else:
                        self.random_votes.discard(me)
                    return
                r=self.find(data)
                check(not r["done"],"This role already has a take.")
                check(r["owner"] in (None,me),"Someone else claimed that role.")
                r["owner"]=None if r["owner"]==me else me
            elif op == "record":
                check(not self.selecting,"Vote for a clip first.")
                check(data.get("shuffleCount",0)==self.shuffle_count,"The roles were shuffled. Check your assignment.")
                check(self.clip and self.roles and all(r["lines"] and (r["owner"] or r["done"]) for r in self.roles),
                      "Assign a player and at least one timed line to every role.")
                self.random_votes.clear()
                self.phase = "recording"
            elif op == "demo":
                self.voting(data)
                self.example()
            else:
                raise Problem("Unknown lobby action.",404)


def receive_upload(stream,path,length):
    """Account for pending request bodies across concurrent packs, clips and takes."""
    global PENDING_UPLOAD_BYTES
    message="Low storage on the game server. Try again after space is freed."
    with UPLOAD_LOCK:
        check(shutil.disk_usage(path.parent).free >= UPLOAD_RESERVE+PENDING_UPLOAD_BYTES+length,message,507)
        PENDING_UPLOAD_BYTES+=length
    pending=length
    try:
        with path.open("xb") as dest:
            transferred=0
            while pending:
                block=stream.read(min(1024**2,pending))
                check(block,"Incomplete upload.")
                dest.write(block)
                pending-=len(block)
                transferred+=len(block)
                with UPLOAD_LOCK:
                    PENDING_UPLOAD_BYTES-=len(block)
                    if pending and transferred>=16*1024**2:
                        check(shutil.disk_usage(path.parent).free >= UPLOAD_RESERVE+PENDING_UPLOAD_BYTES,message,507)
                        transferred=0
    finally:
        with UPLOAD_LOCK:
            PENDING_UPLOAD_BYTES-=pending


def process_pack(room,data,active,upload=None,length=0):
    count_keys=[]
    catalog_key=None
    origin=None
    with capacity(PACK_IMPORTS),scratch(WORK) as folder:
        if data.get("stage"):
            stage=room.staged
            check(stage and data["stage"]==stage["id"],"This selection expired. Reopen the pack.")
            if data.get("cancel"):
                room.discard_stage()
                if isinstance(room,Room) and room.winner:
                    room.import_failed=True
                return {"cancelled":True}
            entries,title=stage["entries"],stage["title"]
            options=packs.choices(entries)
            index=int(number(data["choice"],0,len(options)-1))
        else:
            room.discard_stage()
            filename=None
            if upload:
                title=label(data["name"])
                path=folder/"uploaded.bin"
                receive_upload(upload,path,length)
            else:
                check(isinstance(room,Room),"Choose a local pack.")
                app,item=data["source"],data["id"]
                catalog.validate_id(app,item)
                if app==duboff.SOURCE:
                    title,path=duboff.download(item)
                elif app==catalog.VP:
                    info=catalog.vp_info(item)
                    title,path=info["title"],catalog.vp_download(info,folder)
                    count_keys.append((app,item,info["revision"]))
                elif app==catalog.CV:
                    title,path=catalog.cv_download(item,folder)
                    count_keys.append((app,item,catalog.cv_info(item).get("revision","")))
                elif app==catalog.GB:
                    title,path,single=catalog.banana_download(item,data["file"],folder)
                    count_keys.append((app,item,data["file"]))
                    if single:
                        count_keys.append((app,item,""))
                else:
                    count_keys.append((app,item,""))
                    provider=data.get("provider","steam")
                    try:
                        title,path,filename=catalog.steam_download(app,item,folder,provider)
                    except (catalog.ImportProblem,OSError,ValueError,KeyError,IndexError,TypeError,catalog.HTTPException) as exc:
                        if provider!="auto":
                            raise
                        print("Workshop download failed",app,item,type(exc).__name__,flush=True)
                        raise catalog.ImportProblem("Automatic download failed. Please import the ZIP manually.",502) from exc
            entries=packs.scan(path,folder/"checked",bool(upload and data.get("folder")),filename)
            options=packs.choices(entries)
            check(options,"No playable video or voice clip in this pack.")
            if count_keys and (app!=catalog.GB or single):
                catalog_key=app+"/"+item
            if upload and len(options)==1:
                origin=clipcounts.workshop_origin(entries,options[0][0])
            if len(options)>1:
                stats=packs.choice_counts(entries,options)
                summary=clipcounts.combined(stats)
                clipcounts.store_import(count_keys,summary)
                with LOCK:
                    active()
                    target=room.folder/token()
                    (folder/"checked").replace(target)
                    entries={k:(n,target/f.name) for k,(n,f) in entries.items()}
                    stage=token()
                    menu=dict(stage=stage,choices=[n for _,n in options],choiceCounts=stats)
                    room.staged=dict(id=stage,path=target,entries=entries,title=title,time=time.time(),menu=menu)
                    if isinstance(room,Room):
                        room.import_failed=False
                return dict(menu,counts=summary,catalogKey=catalog_key)
            index=0
        choice,name=options[index]
        if len(options)>1:title=Path(name).stem
        clip,path,music,roles,peaks=prepare_pack(entries,choice,title,folder)
        counts=dict(roleCount=len(roles),lineCount=sum(len(r["lines"]) for r in roles)) if roles else {}
        clipcounts.store_import(count_keys,counts)
        with LOCK:
            active()
            winner=room.winner if isinstance(room,Room) else None
            if isinstance(room,Room):
                check(roles and all(r["lines"] for r in roles),
                      "No timed dialogue found. Add lines in the Clip editor and upload the exported pack.")
            if winner:
                item=room.suggestions[winner]
                clip["catalogItem"]=(item["source"],item["id"])
            room.set_clip(clip,path)
            if music:
                music.replace(room.folder/music.name)
                clip["backing"]=music.name
            for cast_member in roles:
                if cast_member.get("portrait"):
                    thumbnail=room.folder/cast_member["portrait"]
                    (folder/thumbnail.name).replace(thumbnail)
                    room.publish(thumbnail)
            room.roles=roles
            room.peaks=peaks
            if winner:
                room.suggestions.pop(winner)
                room.winner=None
                room.selecting=False
                room.votes.clear()
                room.import_failed=False
    return {"ok":True,"counts":counts,"catalogKey":catalog_key,"workshopId":origin}


def import_winner(room,rev,option):
    def active():
        check(ROOMS.get(room.code) is room and room.rev==rev and room.winner==option,
              "The lobby changed during import.")
    try:
        with LOCK:
            active()
            item=room.suggestions[option]
        process_pack(room,dict(item,provider="auto"),active)
    except Exception as exc:
        print("Winning pack import failed",type(exc).__name__,flush=True)
        with LOCK:
            if room.winner==option:
                room.import_failed=True
    finally:
        with LOCK:
            room.busy=False


def catalog_info(data):
    source,key=data.get("source"),data.get("id")
    catalog.validate_id(source,key,lookup=True)
    if source==duboff.SOURCE:
        info=duboff.info(key)
    elif source==catalog.VP:
        info=catalog.vp_info(key)
    elif source==catalog.CV:
        info=catalog.cv_browse_info(key)
    elif source==catalog.GB:
        info=catalog.banana_info(key)
    else:
        info=catalog.steam_info(source,key)[0]
    return clipcounts.details(info.get("source",source),key,info)


def nomination(data):
    info=catalog_info(data)
    item={k:info[k] for k in ("source","id","title","preview") if k in info}
    if info["source"]==catalog.GB:
        info=next((x for x in info["files"] if x["id"]==data.get("file")),None)
        check(info,"Choose an available GameBanana file.")
        item.update(file=info["id"],variant=info["name"][:120])
    return dict(item,**{k:info[k] for k in ("roleCount","lineCount","perClip") if k in info})


def authenticate(code, key, user=None):
    room = ROOMS.get(code)
    check(room and key in room.players, "You left the lobby or it expired.", 403)
    owner=room.players[key]["user"]
    check(owner is None or owner==user,"Sign in again to continue this game.",401)
    room.last = room.players[key]["seen"] = time.time()
    return room


def public_origin(value):
    if not value:
        return ""
    value=value.lower().removesuffix("/")
    if not re.fullmatch(r"https://[a-z0-9][a-z0-9.-]*(?::[0-9]{1,5})?",value):
        raise ValueError("DUB_PUBLIC_ORIGIN must be an HTTPS origin with no path.")
    return value


PUBLIC_ORIGIN=public_origin(os.environ.get("DUB_PUBLIC_ORIGIN",""))
LOCAL_HOST=re.compile(r"(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]{1,5})?")
CSP=("default-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'; "
     "script-src 'self'; style-src 'self' 'unsafe-inline'; font-src 'self'; connect-src 'self' blob:; "
     "media-src 'self' blob:; img-src 'self' data: blob: https://images.gamebanana.com "
     "https://images.steamusercontent.com https://steamuserimages-a.akamaihd.net "
     "https://media.choicervoicer.com https://app.dub-off.com")


class GameServer(ThreadingHTTPServer):
    # Bound threads before parsing headers, including slow or incomplete requests.
    def __init__(self,*args,**kwargs):
        self.slots=threading.BoundedSemaphore(128)
        super().__init__(*args,**kwargs)

    def process_request(self,request,client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request,client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self,request,client_address):
        try:
            super().process_request_thread(request,client_address)
        finally:
            self.slots.release()


class Handler(BaseHTTPRequestHandler):
    timeout=15
    server_version=PRODUCT
    sys_version=""

    def end_headers(self):
        self.send_header("Content-Security-Policy",CSP)
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("X-Frame-Options","DENY")
        self.send_header("Referrer-Policy","same-origin")
        self.send_header("Permissions-Policy","camera=(), geolocation=(), microphone=(self)")
        self.send_header("Cross-Origin-Resource-Policy","same-origin")
        self.send_header("Cross-Origin-Opener-Policy","same-origin")
        if PUBLIC_ORIGIN:
            self.send_header("Strict-Transport-Security","max-age=31536000")
        super().end_headers()

    def parse_request(self):
        if not super().parse_request():
            return False
        for key in ("Host","Origin","Content-Length","X-Dub","X-Player","X-Meta",
                    "X-Forwarded-Proto","X-Forwarded-For","Cookie","Sec-Fetch-Site"):
            if len(self.headers.get_all(key,[]))>1:
                self.send({"error":"Ambiguous request headers."},400)
                return False
        if ("Transfer-Encoding" in self.headers or not self.path.startswith("/")
                or (self.command=="GET" and self.headers.get("Content-Length","0")!="0")):
            self.send({"error":"Unsupported request framing."},400)
            return False
        host=self.headers.get("Host","").lower()
        self.address=self.client_address[0]
        # Only the container health check may bypass the configured public host.
        if PUBLIC_ORIGIN and self.command=="GET" and self.path=="/" and (
                self.address=="127.0.0.1" and host=="127.0.0.1:8765"):
            return True
        if PUBLIC_ORIGIN:
            valid=("https://"+host==PUBLIC_ORIGIN and self.headers.get("X-Forwarded-Proto")=="https")
            if valid and "X-Forwarded-For" in self.headers:
                try:
                    self.address=str(ipaddress.ip_address(self.headers["X-Forwarded-For"].split(",")[-1].strip()))
                except ValueError:
                    valid=False
        else:
            valid=bool(LOCAL_HOST.fullmatch(host)) and not any(
                h in self.headers for h in ("Forwarded","X-Forwarded-Proto","X-Forwarded-Host"))
        if not valid:
            self.send({"error":"Use the configured HTTPS domain or local development address."},403)
            return False
        site=self.headers.get("Sec-Fetch-Site")
        if self.command=="POST":
            expected=PUBLIC_ORIGIN or "http://"+host
            if (self.headers.get("Origin",expected)!=expected or site not in (None,"same-origin")
                    or self.headers.get("X-Dub")!="1"):
                self.send({"error":"Invalid request origin."},403)
                return False
        elif self.path.startswith(("/media/","/library/","/admin-media/")) and site not in (None,"same-origin","none"):
            self.send({"error":"Invalid media origin."},403)
            return False
        return True

    def set_secret(self,name,value,age=None):
        prefix="__Host-" if PUBLIC_ORIGIN else ""
        flags="; Secure" if PUBLIC_ORIGIN else ""
        if age is not None:
            flags+=f"; Max-Age={age}"
        self.send_header("Set-Cookie",f"{prefix}{name}={value}; HttpOnly; Path=/; SameSite=Strict{flags}")

    def log_message(self, *args):
        pass

    def send(self, obj, status=200):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        if hasattr(self,"new_cookie"):
            self.set_secret("dub_session",self.new_cookie,accounts.LIFETIME if self.new_cookie else 0)
        if hasattr(self,"new_browser"):
            self.set_secret("dub_browser",self.new_browser)
        if status==429:
            self.send_header("Retry-After","60")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        try:
            self.dispatch()
        except (Problem,accounts.AccountError,catalog.ImportProblem) as e:
            self.send({"error": str(e)}, e.status)
        except (ValueError, TypeError, KeyError, RecursionError, OverflowError):
            self.send({"error":"Invalid request."},400)
        except (ConnectionError, TimeoutError):
            pass
        except Exception as exc:
            print("Server error", type(exc).__name__)
            self.send({"error":"Couldn’t finish that. Please try again."}, 500)

    def cookie(self,name="dub_session"):
        key=("__Host-" if PUBLIC_ORIGIN else "")+name
        try:
            cookie=SimpleCookie(self.headers.get("Cookie","")).get(key)
            if cookie and re.fullmatch(r"[A-Za-z0-9_-]{43}",cookie.value):
                return cookie.value
        except CookieError:
            pass
        return ""

    def grant_media(self,player):
        # Native video, image and download requests cannot set X-Player.
        browser=self.cookie("dub_browser")
        if not browser:
            browser=self.new_browser=secrets.token_urlsafe(32)
        player["browser"]=accounts.fingerprint(browser)

    def live_media(self,name):
        browser=self.cookie("dub_browser")
        if not browser:
            return None
        digest=accounts.fingerprint(browser)
        user=accounts.current(self.cookie())
        with LOCK:
            path=FILES.get(name)
            draft=DRAFTS.get((digest,user["id"] if user else None))
            if draft and path and path.parent==draft.folder:
                return path
            if path:
                for room in ROOMS.values():
                    if room.folder==path.parent and any(
                            p.get("browser")==digest and (p["user"] is None or user and p["user"]==user["id"])
                            for p in room.players.values()):
                        return path
        return None

    def message(self,length):
        check(0<length<=8192,"Invalid message size.")
        raw=self.rfile.read(length)
        check(len(raw)==length,"Incomplete message.")
        obj=json.loads(raw.decode("utf-8"))
        check(isinstance(obj,dict),"Expected an object.")
        return obj

    def account(self,op,data):
        cookie=self.cookie()
        user=accounts.current(cookie)
        if op in ("register","login"):
            user,value=accounts.login(data,op=="register",self.address,cookie)
            self.new_cookie=value
        if op in ("me","register","login"):
            if accounts.is_admin(user):
                user["admin"]=True
            return {"user":user,"displayName":accounts.display_name(user["id"]) if user else None}
        if op=="display-name":
            check(user,"Sign in again to save your display name.",401)
            check(data.get("accountId")==user["id"],"Your account changed. Refresh this page.",409)
            accounts.throttle((("display-name",user["id"]),60))
            name=label(data.get("name"))
            check(name.isprintable(),"Use printable characters in your display name.")
            return {"displayName":accounts.display_name(user["id"],name,initial=data.get("initial") is True)}
        if op=="logout":
            accounts.logout(cookie)
            self.new_cookie=""
            return {"user":None}
        check(user,"Sign in to access your library.",401)
        if op=="admin-library":
            check(accounts.is_admin(user),"Access denied.",403)
            accounts.throttle((("admin-library",user["id"]),120))
            return accounts.admin_library(user,data.get("query",""),data.get("kind","all"),data.get("page",0))
        if op=="remove":
            accounts.remove(user["id"],data["item"])
        if op in ("library","remove"):
            return {"items":accounts.library(user["id"])}
        raise Problem("Unknown account action.",404)

    def dispatch(self):
        self.connection.settimeout(120 if self.path.endswith(("/pack","/take","/upload")) else 15)
        check(re.fullmatch(r"[0-9]{1,12}",self.headers.get("Content-Length","")),"Invalid request size.")
        check(len(self.headers.get("X-Meta",""))<=8192,"Invalid metadata size.")
        length = int(self.headers.get("Content-Length", -1))
        key = self.headers.get("X-Player")
        parts = self.path.strip("/").split("/")
        check(parts==["api","create"] or (len(parts)==3 and parts[0]=="api" and parts[2]!="create"
              and (parts[1] in ("account","catalog","editor") or re.fullmatch("[A-Z0-9]{5}",parts[1]))),
              "Unknown route.",404)
        op, code = parts[-1], parts[1]
        if code=="catalog":
            data=self.message(length)
            if op in ("search","info"):
                accounts.throttle((("catalog",self.address),120))
            if op=="sources":
                self.send({"workshops":catalog.search_workshops()})
            elif op=="search":
                with capacity(CATALOG_SEARCHES):
                    result=catalog.search(data)
                result["items"]=[clipcounts.enrich(item) for item in result["items"]]
                self.send(result)
            elif op=="counts":
                self.send(clipcounts.visible(data.get("keys")))
            elif op=="scene-status":
                self.send(duboff.status())
            elif op=="info":
                self.send(catalog_info(data))
            else:
                raise Problem("Invalid catalog action.")
            return
        if code=="account":
            self.send(self.account(op,self.message(length)))
            return
        user=accounts.current(self.cookie())
        self.user=user["id"] if user else None
        if code=="editor" and op not in ("pack","upload"):
            self.editor(op,self.message(length))
            return
        if op=="pack":
            self.pack(code,key,length)
            return
        if op in ("upload","take"):
            check(op!="upload" or code=="editor","Unknown lobby action.",404)
            check(self.headers.get("X-Meta"),"Missing media metadata.")
            data = json.loads(self.headers["X-Meta"])
            check(isinstance(data,dict),"Invalid metadata.")
            with capacity(MEDIA_UPLOADS):
                self.media(code, key, op, length, data)
            return
        data=self.message(length)
        if op=="suggest":
            with LOCK:
                room=authenticate(code,key,self.user)
                room.voting(data)
            accounts.throttle((("catalog",self.address),120))
            with capacity(CATALOG_SEARCHES):
                item=nomination(data)
            with LOCK:
                check(authenticate(code,key,self.user) is room,"The lobby changed.")
                room.suggest(key,data,item)
                result=room.state()
            self.send(result)
            return
        if op in ("create","join"):
            label(data.get("name"))
            number(data.get("avatar",0),0,7)
            accounts.throttle((("lobby",self.address),30))
        suggestions=()
        if op=="create":
            suggestions=lobby_suggestions()
        elif op=="reset":
            with LOCK:
                room=authenticate(code,key,self.user)
                check(room.players[key]["id"]==room.host,"Only the host can do that.",403)
                previous=room.clip
            suggestions=lobby_suggestions(previous)
        with LOCK:
            if op == "create":
                check(len(ROOMS)<100, "Server full. Try again later.")
                while True:
                    code = "".join(secrets.choice(ALPHABET) for _ in range(5))
                    if code not in ROOMS:
                        break
                room=Room(code,suggestions)
                ROOMS[code]=room
                try:
                    result=room.join(data,self.user)
                except Exception:
                    expire(code)
                    raise
                self.grant_media(room.players[result["key"]])
            elif op == "join":
                check(code in ROOMS, "Lobby not found. Check your code.")
                room=ROOMS[code]
                result=room.join(data,self.user)
                self.grant_media(room.players[result["key"]])
            else:
                room = authenticate(code,key,self.user)
                if op=="attach":
                    check(self.user,"Sign in first.",401)
                    room.players[key]["user"]=self.user
                    op="state"
                if op=="state":
                    self.grant_media(room.players[key])
                room.action(key, op, data, suggestions)
                result = room.state(data if op=="state" else None)
                if not room.players:
                    expire(code)
        self.send(result)

    def draft(self,create=False):
        # A draft belongs to this browser and account, never a lobby code.
        browser=self.cookie("dub_browser")
        if not browser and create:
            browser=self.new_browser=secrets.token_urlsafe(32)
        check(browser,"This draft expired. Reload the editor.",410)
        key=accounts.fingerprint(browser),self.user
        if key not in DRAFTS and create:
            accounts.throttle((("draft",self.address),20))
            check(len(DRAFTS)<100,"Editor busy. Try again later.",503)
            DRAFTS[key]=ClipWorkspace()
        draft=DRAFTS.get(key)
        check(draft,"This draft expired. Reload the editor.",410)
        draft.last=time.time()
        return draft

    def editor(self,op,data):
        with LOCK:
            draft=self.draft(op=="open")
            if op not in ("open","state"):
                check(not draft.busy,"Wait for the current task to finish.",409)
                check(data.get("rev")==draft.rev and data.get("scriptVersion")==draft.script_version,
                      "The draft changed. Reload before editing.",409)
                if op=="clear":
                    draft.reset(False)
                elif op=="export":
                    draft.busy="export"
                else:
                    draft.edit(op,data)
            result=draft.snapshot(data if op=="state" else None)
        if op=="export":
            try:
                with capacity(PACK_IMPORTS),scratch(WORK) as folder:
                    path=folder/(token()+".zip")
                    draft.write_pack(path)
                    with LOCK:
                        for old in draft.folder.glob("*.zip"):
                            FILES.pop(old.name,None)
                            discard_temporary(old)
                        dst=path.replace(draft.folder/path.name)
                        draft.publish(dst)
                        result={"file":dst.name}
            finally:
                with LOCK:
                    draft.busy=False
        self.send(result)

    def import_target(self,code,key,data):
        if code=="editor":
            draft=self.draft()
            check(data.get("scriptVersion")==draft.script_version,"The draft changed. Reload before editing.",409)
            return draft
        room=authenticate(code,key,self.user)
        check(room.host==room.players[key]["id"] and room.phase=="lobby",
              "Only the host can import in a lobby.")
        return room

    def pack(self,code,key,length):
        upload=self.headers.get("X-Meta")
        check(0<length<=(catalog.MAX_PACK if upload else 8192),"Pack size must be under 1 GiB.")
        data=json.loads(upload) if upload else self.message(length)
        check(isinstance(data,dict),"Invalid metadata.")
        with LOCK:
            room=self.import_target(code,key,data)
            rev=room.rev
            check(rev==data["rev"] and not room.busy,"Wait for the current import to finish.")
            if code!="editor":
                if room.winner:
                    check(data.get("winner")==room.winner and
                          (data.get("stage") or (upload and room.import_failed and
                           room.suggestions[room.winner]["source"] in catalog.STEAM)),
                          "A clip has already won the vote.")
                else:
                    room.voting(data)
            room.busy="pack"
        def active():
            check(self.import_target(code,key,data) is room and room.rev==rev,"Clip changed during import.")
        try:
            result=process_pack(room,data,active,self.rfile if upload else None,length)
        except Exception:
            with LOCK:
                if code!="editor" and room.winner:
                    room.discard_stage()
                    room.import_failed=True
            raise
        finally:
            with LOCK:
                room.busy=False
                if code!="editor":
                    room.resolve_votes()
        self.send(result)

    def media(self, code, key, op, length, data):
        upload = op == "upload"
        check(0 < length <= (MAX_UPLOAD if upload else 512*1024**2), "File is empty or too large.")
        with LOCK:
            room=self.import_target(code,key,data) if upload else authenticate(code,key,self.user)
            rev = room.rev
            check(rev == data["rev"], "Round changed.")
            if upload:
                check(not room.busy,"Wait for the current import to finish.")
                start,duration,height=selection(data)
                room.busy = True
            else:
                r = room.find(data)
                check(room.phase == "recording" and r["owner"]==room.players[key]["id"] and not r["done"],
                      "That role is unavailable.")
                offset = number(data["offset"],-3,30)
                item = next((x for x in r["lines"] if x["id"]==data.get("line")),None)
                check(item and not item["done"],"Select a line that still needs a take.")
                duration = item["end"]-item["start"]
        try:
            with scratch(WORK) as folder:
                path = Path(folder) / "input"
                out = Path(folder) / (token() + (".mp4" if upload else ".wav"))
                receive_upload(self.rfile,path,length)
                if upload:
                    duration = prepare_clip(path,start,duration,out,height)
                    peaks=waveform(out)
                else:
                    prepare_take(path,offset,duration,out)
                with LOCK:
                    current=self.import_target(code,key,data) if upload else authenticate(code,key,self.user)
                    check(current is room and room.rev==rev,"Clip changed during upload.")
                    if upload:
                        room.set_clip(dict(kind="file", name=label(data["name"]), duration=duration,height=height),out)
                        room.peaks=peaks
                    else:
                        check(room.phase=="recording" and r["owner"]==room.players[key]["id"] and not item["done"],
                              "That take is no longer needed.")
                        dest = room.folder/out.name
                        owner=room.players[key]["user"]
                        player=room.players[key]
                        accounts.save(out,{owner},room.clip,room.round_id,r["name"],item)
                        room.credits[(player["id"],r["id"])]=dict(name=player["name"],role=r["name"])
                        if owner:
                            room.contributors.add(owner)
                        out.replace(dest)
                        room.takes[item["id"]] = (dest,item["start"])
                        item["done"] = True
                        room.script_version+=1
                        r["done"] = all(x["done"] for x in r["lines"])
                        if all(item["done"] for item in room.roles):
                            room.begin_mix()
        finally:
            if upload:
                with LOCK:
                    room.busy = False
        self.send({"ok":True})

    def do_GET(self):
        url = self.path.partition("?")[0]
        private=url.startswith(("/library/","/admin-media/"))
        if private:
            user=accounts.current(self.cookie())
            if url.startswith("/admin-media/"):
                path=accounts.admin_lookup(user,url.removeprefix("/admin-media/"))
            else:
                path=accounts.lookup(user["id"],url[9:]) if user else None
        elif url in ("/editor","/editor/"):
            path=EDITOR_INDEX
        elif url.startswith("/media/"):
            path=self.live_media(url[7:])
        else:
            path = (PUBLIC / (url[1:] or "index.html")).resolve()
            if PUBLIC not in path.parents:
                path = None
        if path in (INDEX,EDITOR_INDEX):
            page=EDITOR_PAGE if path==EDITOR_INDEX else HOME_PAGE
            self.send_response(200)
            self.send_header("Content-Type","text/html; charset=utf-8")
            self.send_header("Content-Length",str(len(page)))
            self.send_header("Cache-Control","no-cache")
            self.end_headers()
            self.wfile.write(page)
            return
        if not path or path.is_symlink() or not path.is_file():
            self.send_error(404)
            return
        with path.open("rb") as f:
            size = os.fstat(f.fileno()).st_size
            start, end = 0, size-1
            span = re.fullmatch(r"bytes=([0-9]{0,19})-([0-9]{0,19})", self.headers.get("Range",""))
            if span:
                a,b = span.groups()
                start = int(a) if a else max(0,size-int(b or size))
                if a and b:
                    end = min(int(b),end)
                if start>end:
                    self.send_error(416)
                    return
            self.send_response(206 if span else 200)
            self.send_header("Content-Type", mimetypes.guess_type(path.name)[0] or "application/octet-stream")
            self.send_header("Accept-Ranges","bytes")
            self.send_header("Content-Length",str(end-start+1))
            self.send_header("Cache-Control","private, no-store" if private or url.startswith("/media/") else "no-cache")
            if span:
                self.send_header("Content-Range",f"bytes {start}-{end}/{size}")
            self.end_headers()
            f.seek(start)
            try:
                while start<=end:
                    chunk=f.read(min(end-start+1,128*1024))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    start+=len(chunk)
            except ConnectionError:
                pass


def expire(code):
    room=ROOMS.pop(code)
    room.rev+=1
    for name,path in list(FILES.items()):
        if path.parent == room.folder:
            del FILES[name]
    discard_temporary(room.folder)


def discard_draft(key):
    draft=DRAFTS.pop(key)
    draft.reset(False)
    discard_temporary(draft.folder)


def cleanup():
    while True:
        time.sleep(60)
        retry_removals()
        with LOCK:
            for key,draft in list(DRAFTS.items()):
                if draft.busy:
                    continue
                if draft.staged and draft.staged["time"]<time.time()-600:
                    draft.discard_stage()
                if draft.last<time.time()-7200:
                    discard_draft(key)
            for code in list(ROOMS):
                room=ROOMS[code]
                if room.staged and not room.busy and room.staged["time"]<time.time()-600:
                    room.discard_stage()
                    if room.winner:
                        room.import_failed=True
                if ROOMS[code].last < time.time()-7200:
                    expire(code)


def serve(host, port):
    global WORK
    if os.name=="posix":
        os.umask(0o077)
    accounts.initialize()
    for tool in ("ffmpeg","ffprobe"):
        if not shutil.which(tool):
            raise SystemExit(f"Install {tool} on PATH first.")
    with scratch(PUBLIC.parent / ".sessions") as WORK:
        threading.Thread(target=cleanup,daemon=True).start()
        with GameServer((host,port),Handler) as http:
            print(f"{GAME_NAME}  http://{host}:{port}",flush=True)
            http.serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--host",default="127.0.0.1")
    parser.add_argument("--port",type=int,default=8765)
    options=parser.parse_args()
    serve(options.host,options.port)
