// All imports use a local MP4 timeline for recording and playback.
const sleep = ms => new Promise(resolve => setTimeout(resolve,ms))
export const micEffects = [
  {key:'autoGainControl', label:'Automatic gain', hint:'Keeps your voice at a steady volume.'},
  {key:'noiseSuppression', label:'Noise suppression', hint:'Reduces background noise.'},
  {key:'echoCancellation', label:'Echo cancellation', hint:'Reduces sound picked up from speakers.'}
]

export function micVolume(){
  const value=Number(localStorage.getItem('dubMic.volume')??100)
  return Number.isFinite(value)?Math.min(200,Math.max(0,value)):100
}

// The test meter and the recorder sample the same post-gain signal.
// Nothing connects to the loudspeakers.
export function micInput(context,stream){
  const source=context.createMediaStreamSource(stream)
  const gain=context.createGain(),meter=context.createAnalyser()
  gain.gain.value=micVolume()/100
  meter.fftSize=2048
  const data=new Float32Array(meter.fftSize)
  source.connect(gain)
  gain.connect(meter)
  return {
    gain,
    level(){
      meter.getFloatTimeDomainData(data)
      let sum=0
      for(const v of data)sum+=v*v
      return Math.sqrt(sum/data.length)
    },
    close(){source.disconnect();gain.disconnect();meter.disconnect()}
  }
}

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
  async premiere(seconds,progress){
    const video=this.video
    video.muted=false
    const position=()=>Math.max(0,Math.min(seconds(),this.clip.duration))
    if(Math.abs(this.time-position())>.04)video.currentTime=position()
    try{
      await this.play()
      while(!this.dead&&seconds()<this.clip.duration){
        const drift=position()-this.time
        if(!video.seeking&&!video.ended){
          // Avoid repeated small seeks, which can interrupt the audio.
          if(Math.abs(drift)>.2)video.currentTime=position()
          video.playbackRate=Math.abs(drift)<.025?1:1+Math.max(-.05,Math.min(.05,drift*.6))
          if(video.paused)await video.play()
        }
        progress(Math.min(this.clip.duration,Math.max(0,this.time)))
        await sleep(80)
      }
      if(!this.dead)progress(this.clip.duration)
    }finally{
      video.playbackRate=1
      this.stop()
    }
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
    release(this.output?.stream)
    this.input?.close()
    this.context?.close()
    this.context=this.output=this.input=null
    this.liveTrace=null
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
        if(globalThis.AudioContext){
          this.context=new AudioContext({latencyHint:'interactive'})
          await this.context.resume()
          if(!active())return
        }
        const stream=await microphone()
        if(!active()){release(stream);return}
        this.stream=stream
        if(this.context){
          this.input=micInput(this.context,stream)
          this.output=this.context.createMediaStreamDestination()
          this.input.gain.connect(this.output)
        }
      }
      await screen.cue(type!=='preview'&&!(recording&&this.guide),position)
      if(!active())return
      let blob,started,recorderError=false
      const levels=recording?new Float32Array(Math.ceil(screen.duration*25)):null
      const checkMic=()=>{
        if(!this.stream.getAudioTracks().some(track=>track.readyState==='live')||recorderError)
          throw Error('Microphone disconnected. Check your microphone and record this line again.')
      }
      if(recording){
        checkMic()
        const rec=this.recorder=new MediaRecorder(this.output?.stream||this.stream)
        rec.onerror=()=>{recorderError=true}
        blob=new Promise(resolve=>{
          const chunks=[]
          rec.ondataavailable=e=>chunks.push(e.data)
          rec.onstop=()=>resolve(new Blob(chunks,{type:rec.mimeType}))
        })
        for(let n=3;n>0;n--){
          checkMic()
          this.status('count','Recording in '+n+'…')
          await sleep(n===1?700:1000)
          if(!active())return
        }
        checkMic()
        rec.start()
        started=performance.now()
        // Capture a lead-in while still counting down. Trim it from review and mix.
        await sleep(300)
        if(!active())return
        checkMic()
        this.liveTrace=levels
      }else if(review){
        this.audio=new Audio(this.url)
        await screen.waitFor(()=>this.audio.readyState>=2,()=>!active())
        this.audio.currentTime=Math.max(0,this.offset)
        await screen.waitFor(()=>!this.audio.seeking&&this.audio.readyState>=2,()=>!active())
      }
      if(review)await Promise.all([screen.play(),this.audio.play()])
      else await screen.play()
      if(!active())return
      const lead=recording?(performance.now()-started)/1000-screen.time:0
      let last=-1
      while(active()&&!screen.ended&&!this.early){
        if(screen.error)throw screen.error
        if(recording)checkMic()
        const t=Math.max(0,screen.time)
        if(recording&&this.input){
          const index=Math.floor(t*25)
          if(index<levels.length)levels[index]=Math.max(levels[index],this.input.level())
        }
        if(recording && Math.abs((performance.now()-started)/1000-lead-t)>.15)
          throw Error('Playback stalled. Please retake this role.')
        if(review&&!this.audio.seeking&&Math.abs(this.audio.currentTime-this.offset-t)>.08&&!this.audio.ended)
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
        this.trace=levels
        this.blob=take
        this.url=URL.createObjectURL(take)
        this.offset=lead
      }
    }finally{
      if(active()){this.finish();this.status('idle')}
    }
  }
}
