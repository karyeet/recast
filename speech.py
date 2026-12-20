"""Local voice clustering, transcription and timeline construction."""
import json
import math
import os
import re
import subprocess
import sys
import wave
from array import array
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TOOLS = ROOT / ".tools"
ASR = TOOLS / "Release" / "whisper-cli.exe"
DIAR = TOOLS / "sherpa-onnx-offline-speaker-diarization.exe"
SEG = TOOLS / "sherpa-onnx-pyannote-segmentation-3-0" / "model.onnx"
EMBED = TOOLS / "speaker.onnx"
MODEL = TOOLS / "whisper.bin"
DEMO = "HFhX6Ig_RkA"


def stream(args,on_line,timeout,**options):
    """Drain tool output while the caller enforces the process timeout."""
    with subprocess.Popen(list(map(str,args)),stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                          text=True,encoding="utf8",errors="replace",**options) as process:
        def read():
            for line in process.stdout:
                on_line(line.rstrip("\r\n"))
        with ThreadPoolExecutor(max_workers=1) as pool:
            reader=pool.submit(read)
            try:
                reader.result(timeout=timeout)
                return process.wait(timeout=timeout)
            except TimeoutError:
                process.kill()
                raise subprocess.TimeoutExpired(args,timeout)
            except Exception:
                process.kill()
                raise


def run(args,folder,on_line,timeout=200):
    # Keep runtime caches and any transient files in the project.
    env = dict(os.environ, TMP=str(folder), TEMP=str(folder), TMPDIR=str(folder),
               CUDA_CACHE_PATH=str(folder/"cuda-cache"), DENO_DIR=str(folder/"deno-cache"),
               DENO_NO_UPDATE_CHECK="1")
    if stream(args,on_line,timeout,cwd=folder,env=env):
        raise RuntimeError("Media tool failed")


def download_status(line,report):
    if line.startswith("MERGE Merger"):
        report("Combining video and audio")
        return
    match=re.fullmatch(r"DL (\S+) (\d+) (\d+|NA)",line)
    if match:
        codec,done,total=match.groups()
        label="Downloading audio" if codec=="none" else "Downloading video"
        size=int(total) if total!="NA" else 0
        percent=100*int(done)/size if size else None
        report(label,percent,detail=f"{int(done)/1e6:.1f} MB")


def download(video,folder,height,report):
    if video==DEMO and (TOOLS/"sample-720.mp4").exists():
        return TOOLS/"sample-720.mp4", "YouTube example"
    exe=TOOLS/"yt-dlp.pyz"
    args=[sys.executable,"-B",exe] if exe.exists() else ["yt-dlp"]
    if os.name=="nt" and (TOOLS/"deno.exe").exists():
        args += ["--js-runtimes", "deno:"+str(TOOLS/"deno.exe")]
    title="YouTube video"
    def handle(line):
        nonlocal title
        if line.startswith("TITLE "):
            title=json.loads(line[6:]).strip()[:80] or title
        else:
            download_status(line,report)
    run([*args,"--ignore-config","--no-cache-dir","--no-playlist","--progress","--newline",
         "--progress-delta","0.4","--progress-template",
         "download:DL %(info.vcodec)s %(progress.downloaded_bytes)s %(progress.total_bytes)s",
         "--progress-template","postprocess:MERGE %(progress.postprocessor)s",
         "--match-filter","!is_live","--max-filesize","20G","--merge-output-format","mkv",
         "--print","after_move:TITLE %(title)j","-f",f"bv[height<={height}]+ba/b[height<={height}]/wv+ba/w",
         "-o","source.%(ext)s","https://www.youtube.com/watch?v="+video],folder,handle,timeout=10800)
    return next(folder.glob("source.*")),title


def media_progress(report,label,duration):
    report(label)
    def update(line):
        if line.startswith("out_time_us=") and line[12:].isdigit():
            seconds=int(line[12:])/1e6
            if duration:
                report(label,min(99,100*seconds/duration))
            else:
                report(label,detail=f"{int(seconds)} s processed")
    return update


def reference(clip,folder,source,report=None):
    update=media_progress(report,"Extracting audio",clip["duration"]) if report else lambda line:None
    run(["ffmpeg","-v","error","-nostats","-progress","pipe:1","-y","-i",source,"-t",clip["duration"],
         "-vn","-ar",16000,"-ac",1,"speech.wav"],folder,update,timeout=None)


def recognize(folder,report=None):
    command = [ASR if os.name=="nt" and ASR.exists() else "whisper-cli","-m",MODEL,"-f","speech.wav",
               "-l","auto","-ojf","-of","text","-ml",1,"-sow","-t",6,"-bs",1,"-pp"]
    label="Transcribing dialogue"
    def update(line):
        match=re.search(r"progress\s*=\s*(\d+)%",line)
        if report and match:
            report(label,int(match[1]),lane="text")
    try:
        run(command,folder,update,timeout=None)
    except RuntimeError:
        label="Retrying transcription on CPU"
        if report:
            report(label,lane="text")
        run(command+["-ng"],folder,update,timeout=None)
    transcript=json.loads((folder/"text.json").read_text(encoding="utf8"))
    if report:
        report("Transcribing dialogue",100,lane="text")
    return [(s["offsets"]["from"]/1000,s["offsets"]["to"]/1000,s["text"].strip())
            for s in transcript["transcription"] if s["text"].strip()]


def speakers(folder,count,report=None):
    turns=[]
    def update(line):
        match=re.fullmatch(r"progress\s+([\d.]+)%",line)
        if report and match:
            report("Identifying speakers",float(match[1]),lane="voices")
        for a,b,n in re.findall(r"([\d.]+) -- ([\d.]+) speaker_(\d+)",line):
            turns.append((float(a),float(b),int(n)))
    run([DIAR if os.name=="nt" and DIAR.exists() else "sherpa-onnx-offline-speaker-diarization",
         "--segmentation.pyannote-model="+str(SEG),"--embedding.model="+str(EMBED),
         "--clustering.num-clusters="+str(count or -1),"--clustering.cluster-threshold=0.57",
         "--min-duration-off=0.24","--min-duration-on=0.18","speech.wav"],folder,update,timeout=None)
    if report:
        report("Identifying speakers",100,lane="voices")
    return turns


def build_lines(turns,words,length):
    if not turns:
        return []
    groups=[[] for s in turns]
    cursor=0
    for a,b,word in words:
        while cursor+1<len(turns) and turns[cursor][1]<a-.42:
            cursor+=1
        last=cursor+1
        while last<len(turns) and turns[last][0]<=b+.42:
            last+=1
        def score(i):
            x,y,_=turns[i]
            return min(b,y)-max(a,x), -abs(x+y-a-b)
        i=max(range(cursor,last),key=score)
        if score(i)[0]>-.42:
            groups[i].append((a,b,word))
    lines=[]
    for (a,b,speaker),group in zip(turns,groups):
        start=max(0,a-.16)
        end=min(length,b+.2)
        if end-start < .25:
            continue
        text=[]
        for x,y,word in group:
            text.append(word)
            if (y-start>7 or (y-start>1 and word.endswith((".","?","!")))) and end-y>1:
                lines.append([speaker,start,y," ".join(text)])
                start=y
                text=[]
        if text or not group:
            lines.append([speaker,start,end," ".join(text)])
    return lines


def peaks(folder):
    with wave.open(str(folder/"speech.wav"),"rb") as f:
        values=[]
        while raw:=f.readframes(640):
            data=array("h",raw)
            # Keep speech dynamics instead of saturating on individual loud samples.
            rms=math.sqrt(sum(v*v for v in data)/len(data))/32768
            values.append(round(1000*rms))
    return values


def analyze(clip,folder,source=None,count=0,report=None):
    reference(clip,folder,source,report)
    if report:
        report("Identifying speakers",lane="voices")
        report("Transcribing dialogue",lane="text")
    with ThreadPoolExecutor(max_workers=2) as pool:
        diar=pool.submit(speakers,folder,count,report)
        words=recognize(folder,report)
        turns=diar.result()
    if report:
        report("Matching lines to speakers")
    lines=build_lines(turns,words,clip["duration"])
    if not lines:
        raise ValueError("No voices detected")
    if report:
        report("Building waveform",detail=f"{len(lines)} lines")
    return dict(lines=lines,peaks=peaks(folder))
