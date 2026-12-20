// All imports use a local MP4 timeline for recording and playback.
const sleep = ms => new Promise(resolve => setTimeout(resolve,ms))
export const micEffects = [
  {key:'autoGainControl', label:'Automatic gain', hint:'Keeps your voice at a steady volume.'},
  {key:'noiseSuppression', label:'Noise suppression', hint:'Reduces background noise.'},
  {key:'echoCancellation', label:'Echo cancellation', hint:'Reduces sound picked up from speakers.'}
]

export function micConstraints(){
  const supported=navigator.mediaDevices?.getSupportedConstraints?.()
  const audio={}
  if(localStorage.dubMic)audio.deviceId=localStorage.dubMic
  for(const {key} of micEffects){
    if(!supported||supported[key])audio[key]=localStorage.getItem('dubMic.'+key)!=='off'
  }
  return audio
}

export async function microphone(){
  if (!navigator.mediaDevices?.getUserMedia)
    throw Error('Microphone access requires HTTPS or localhost.')
  try {
    return await navigator.mediaDevices.getUserMedia({audio:micConstraints()})
  } catch {
    throw Error('No microphone access. Check your device and allow microphone access in this browser.')
  }
}
export function release(stream){stream?.getTracks().forEach(track=>track.stop())}

export class Screen {
  constructor(el,clip,mix,fail){
    this.clip=clip
    this.el=el
    this.range()
    this.generation=0
    this.video=document.createElement('video')
    this.video.playsInline=true
    this.video.preload='auto'
    this.video.src='/media/'+(mix||this.clip.file)
    this.video.onerror=()=>{
      if(!this.dead){
        this.error=Error('Video unavailable. Try another clip.')
        fail(this.error)
      }
    }
    this.el.replaceChildren(this.video)
  }
  range(start=0,end=this.clip.duration){
    this.offset=start
    this.duration=end-start
  }
  get time(){return this.video.currentTime-this.offset}
  get ended(){return this.video.ended||this.time>=this.duration}
  async waitFor(test,stop=()=>false){
    for(let i=0;i<400;i++){
      if(stop()||this.dead)throw Error('Cancelled')
      if(this.error)throw this.error
      if(test())return
      await sleep(40)
    }
    throw Error('Video took too long to load. Check the clip and try again.')
  }
  async cue(muted=true,position=0){
    this.stop()
    const key=this.generation
    this.video.muted=muted
    this.video.currentTime=this.offset+position
    await this.waitFor(()=>this.video.readyState>=2&&!this.video.seeking,()=>key!==this.generation)
  }
  play(){return this.video.play()}
  stop(){
    this.generation++
    this.video.pause()
  }
  dispose(){
    this.dead=true
    this.video.ontimeupdate=null
    this.stop()
    this.video.removeAttribute('src')
    this.video.load()
    this.el.replaceChildren()
  }
  async unlock(){
    // Prime audio under the listener's click so the server can start it later.
    this.video.muted=false
    this.video.volume=0
    try{await this.video.play()}finally{this.video.pause();this.video.volume=1}
    await this.cue(false)
  }
  async premiere(seconds){
    this.video.muted=false
    this.video.currentTime=Math.max(0,seconds())
    await this.play()
    while(!this.dead && seconds()<this.clip.duration){
      const expected=seconds()
      if(Math.abs(this.time-expected)>.18&&!this.video.seeking)this.video.currentTime=expected
      if(this.video.paused&&!this.video.ended)await this.video.play()
      await sleep(200)
    }
    this.stop()
  }
}

// The start of the recorder precedes playback. Preserve that lead-in until mixing.
export class Session{
  constructor(screen,onChange){
    this.screen=screen
    this.change=onChange
    this.mode='idle'
    this.offset=0
    this.generation=0
  }
  status(mode,msg=''){
    this.mode=mode
    this.message=msg
    this.change()
  }
  cancel(){
    this.generation++
    this.finish()
    this.status('idle')
  }
  finish(){
    if(this.recorder?.state==='recording')this.recorder.stop()
    release(this.stream)
    this.audio?.pause()
    this.screen.stop()
  }
  dispose(){
    this.generation++
    this.finish()
    if(this.url)URL.revokeObjectURL(this.url)
  }
  async run(type,position=0){
    if(this.mode!=='idle')return
    this.early=false
    const id=++this.generation
    const active=()=>this.generation===id
    const screen=this.screen, recording=type==='record', review=type==='review'
    this.status('loading',recording?'Getting your microphone ready…':'Loading clip…')
    try{
      if(recording){
        const stream=await microphone()
        if(!active()){release(stream);return}
        this.stream=stream
      }
      await screen.cue(type!=='preview'&&!(recording&&this.guide),position)
      if(!active())return
      let blob,started,recorderError=false
      const checkMic=()=>{
        if(!this.stream.getAudioTracks().some(track=>track.readyState==='live')||recorderError)
          throw Error('Microphone disconnected. Check your microphone and record this line again.')
      }
      if(recording){
        checkMic()
        const rec=this.recorder=new MediaRecorder(this.stream)
        rec.onerror=()=>{recorderError=true}
        blob=new Promise(resolve=>{
          const chunks=[]
          rec.ondataavailable=e=>chunks.push(e.data)
          rec.onstop=()=>resolve(new Blob(chunks,{type:rec.mimeType}))
        })
        for(let n=3;n>0;n--){
          checkMic()
          this.status('count','Recording in '+n+'…')
          await sleep(950)
          if(!active())return
        }
        checkMic()
        rec.start()
        started=performance.now()
      }else if(review){
        this.audio=new Audio(this.url)
        await screen.waitFor(()=>this.audio.readyState>=2,()=>!active())
        this.audio.currentTime=Math.max(0,this.offset)
      }
      await screen.play()
      if(!active())return
      const lead=recording?(performance.now()-started)/1000-screen.time:0
      if(review)await this.audio.play()
      let last=-1
      while(active()&&!screen.ended&&!this.early){
        if(screen.error)throw screen.error
        if(recording)checkMic()
        const t=Math.max(0,screen.time)
        if(recording && Math.abs((performance.now()-started)/1000-lead-t)>.65)
          throw Error('Playback stalled. Please retake this role.')
        if(review&&Math.abs(this.audio.currentTime-this.offset-t)>.25&&!this.audio.ended)
          this.audio.currentTime=Math.max(0,t+this.offset)
        if(Math.floor(t)!==last){
          last=Math.floor(t)
          this.status(type,(recording?'● Recording':review?'Your take':'Original')+' · '+last+' / '+Number(screen.duration.toFixed(2))+'s')
        }
        await sleep(20)
      }
      if(!active())return
      if(recording)checkMic()
      this.finish()
      this.early=false
      if(recording){
        const take=await blob
        if(!active())return
        if(recorderError||!take.size)throw Error('No audio recorded. Check your microphone.')
        if(this.url)URL.revokeObjectURL(this.url)
        this.blob=take
        this.url=URL.createObjectURL(take)
        this.offset=lead
      }
    }finally{
      if(active()){this.finish();this.status('idle')}
    }
  }
}
