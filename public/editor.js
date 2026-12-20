import {$,esc,toast,error,bind,set,button,modal,close,confirmAction,timestamp} from './ui.js'
import {icon} from './art.js'
import {Screen,Session} from './media.js'
function setupPreview(){
  const {video,clip}=screen
  const seek=$('previewSeek')
  seek.max=clip.duration
  $('previewDuration').textContent=timestamp(clip.duration)
  const refresh=()=>{
    const t=Math.min(video.currentTime,clip.duration)
    seek.value=t
    $('previewTime').textContent=timestamp(t)
    seek.setAttribute('aria-valuetext',timestamp(t)+' of '+timestamp(clip.duration))
  }
  video.ontimeupdate=refresh
  seek.oninput=()=>{
    const t=Number(seek.value)
    if(playingLine){
      if(session.mode!=='idle')session.cancel()
      playingLine=''
      screen.range()
    }
    video.currentTime=t
    refresh()
  }
  refresh()
}

function importClip(youtube){
  if(session&&session.mode!=='idle')session.cancel()
  let url
  modal(youtube?'YouTube video':'Upload video',`
    <div><label for="source">${youtube?'Video link':'Choose video'}</label>
    ${youtube?'<input type="url" id="source" placeholder="https://youtu.be/...">':'<input type="file" accept="video/*,.mkv,.avi" id="source"><video id="sample" playsinline controls hidden></video>'}</div>
    <div class="row">
      <div><label for="rangeMode">Length</label><select id="rangeMode"><option value="full">Full video</option><option value="trim">Trim video</option></select></div>
      <div><label for="height">Quality</label><select id="height"><option value="720">Up to 720p</option><option value="360">Up to 360p</option></select></div>
    </div>
    <div class="row" id="trim" hidden>
      <div><label for="from">Start (sec)</label><input type="number" id="from" min="0" value="0" step="any"></div>
      <div><label for="to">End (sec)</label><input type="number" id="to" min="0" value="60" step="any"></div>
    </div>
    <small>${youtube?'The server downloads the video for dubbing. Use a public video you have permission to download.':'Files up to 20 GiB. The server receives the entire file.'}</small>
    ${state.clip?'<b>Importing replaces the current draft.</b>':''}
    ${button('import','Import video','yellow')}
  `,()=>{if(url)URL.revokeObjectURL(url)})
  $('rangeMode').onchange=()=>{$('trim').hidden=$('rangeMode').value==='full'}
  if(youtube && state.clip?.video){
    $('source').value='https://www.youtube.com/watch?v='+state.clip.video
    $('from').value=state.clip.sourceStart||0
    $('to').value=Number($('from').value)+state.clip.duration
    $('height').value=state.clip.height||720
    $('source').select()
  }else if(!youtube){
    const sample=$('sample')
    $('source').onchange=()=>{
      const file=$('source').files[0]
      if(url)URL.revokeObjectURL(url)
      if(!file)return
      sample.src=url=URL.createObjectURL(file)
      sample.hidden=false
      sample.onloadedmetadata=()=>{$('from').value=0;$('to').value=sample.duration.toFixed(3)}
      sample.onerror=()=>{sample.hidden=true;toast('No local preview. You can still try importing this file.')}
    }
  }
  bind('import',async()=>{
    const data={height:Number($('height').value)}
    if($('rangeMode').value==='trim'){
      data.offset=Number($('from').value)
      data.duration=Number($('to').value)-data.offset
      if(data.offset<0||!(data.duration>=.25))throw Error('Choose a valid start and end time.')
    }
    let file
    if(youtube){
      let link
      try{link=new URL($('source').value)}catch{throw Error('Enter a YouTube video URL.')}
      if(!/(^|\.)(youtube\.com|youtu\.be)$/.test(link.hostname))throw Error('Use a YouTube link.')
      data.video=link.searchParams.get('v')||link.pathname.split('/').pop()
      if(!/^[a-zA-Z0-9_-]{11}$/.test(data.video))throw Error('Check the YouTube video link.')
    }else{
      file=$('source').files[0]
      if(!file||file.size>20*1024**3)throw Error('Choose a file up to 20 GiB.')
      data.name=file.name.slice(0,24)
    }
    close()
    await api(youtube?'youtube':'upload',data,file)
  })
}
function allLines(){
  return state.roles.flatMap(r=>r.lines.map(x=>({...x,role:r.id,owner:r.owner,name:r.name}))).sort((a,b)=>a.start-b.start)
}
function renderScript(){
  const list=$('script').querySelector('.list')
  const scroll=list?.scrollTop||0
  const lines=allLines()
  const busy=!!state.busy||waiting
  const imported=state.clip.packLines&&lines.length
  set('script','<div class="row"><h3>Dialogue</h3>'+button('detect',imported?'Replace with detection':'Detect lines',imported?'mini':'mini cyan','',busy)+'</div>'+
    (imported?'<strong>Lines imported from the pack. Detection is optional.</strong>':'')+
    '<p class="sub">'+(lines.length?'Check the timing and voice for each line. Click a line to change it.':'Detect the dialogue automatically, or add roles and time each line yourself.')+'</p>'+
    '<div class="list">'+lines.map(x=>'<div class="cue'+(playingLine===x.id&&session.mode!=='idle'?' active':'')+'">'+
      '<button class="icon" id="listen'+x.id+'" aria-label="Hear line" '+(busy?'disabled':'')+'>'+icon(playingLine===x.id&&session.mode!=='idle'?'stop':'play')+'</button>'+
      '<button class="scriptLine" id="edit'+x.id+'" '+(busy?'disabled':'')+'><small>'+timestamp(x.start)+' – '+timestamp(x.end)+' · '+esc(x.name)+'</small>'+
      '<span>'+esc(x.text||'Add dialogue')+'</span></button></div>').join('')+'</div>'+
    button('addLine','Add line','mini','plus',!state.roles.length||busy))
  const nextList=$('script').querySelector('.list')
  if(nextList!==list)nextList.scrollTop=scroll
  bind('detect',()=>{
    if(session.mode!=='idle')session.cancel()
    modal('Detect dialogue','<p>Whisper transcribes the clip. Speaker detection groups similar voices. Review the results before saving.</p>'+
      '<div><label for="voices">Number of voices</label><input id="voices" type="number" min="1" max="16" placeholder="Auto"></div>'+
      '<small>This replaces the current roles and lines. Review the speaker labels before casting.</small>'+button('scan','Detect lines','yellow'))
    bind('scan',()=>{const count=Number($('voices').value);close();return api('analyze',{count})})
  })
  if(busy)return
  bind('addLine',()=>editLine())
  for(const x of lines){
    bind('edit'+x.id,()=>editLine(x))
    bind('listen'+x.id,()=>{
      if(session.mode!=='idle'){
        session.cancel()
        if(playingLine===x.id)return
      }
      playingLine=x.id
      screen.range(x.start,x.end)
      return session.run('preview')
    })
  }
}
function editLine(line={}){
  if(session.mode!=='idle')session.cancel()
  const t=Math.max(0,Math.min(screen.video.currentTime,state.clip.duration-.25))
  const opts=state.roles.map(r=>'<option value="'+r.id+'" '+(r.id===line.role?'selected':'')+'>'+esc(r.name)+'</option>').join('')
  modal(line.id?'Edit line':'Add line',`
    <div><label for="voice">Voice</label><select id="voice">${opts}</select></div>
    <div class="row">
      <div><label for="startTime">Start (sec)</label><input type="number" id="startTime" min="0" step=".01" value="${line.start??t.toFixed(2)}"></div>
      <div><label for="endTime">End (sec)</label><input type="number" id="endTime" step=".01" value="${line.end??Math.min(t+4,state.clip.duration).toFixed(2)}"></div>
    </div>
    <small>Times are relative to this ${state.clip.duration.toFixed(1)}s selection.</small>
    <div><label for="words">Dialogue</label><textarea id="words" placeholder="Optional line or acting cue" maxlength="600">${esc(line.text||'')}</textarea></div>
    <div class="actions">${line.id?button('removeLine','Delete'):''}${button('saveLine','Save line','yellow')}</div>`)
  bind('removeLine',async()=>{await api('unline',{role:line.role,line:line.id});close()})
  bind('saveLine',async()=>{
    await api('line',{line:line.id,role:$('voice').value,start:$('startTime').value,end:$('endTime').value,text:$('words').value})
    close()
  })
}


let state={roles:[]},screen,session,playingLine='',waiting='',pollTimer
const tasks={open:'Opening draft...',upload:'Preparing video...',export:'Building ZIP...',pack:'Reading pack...'}

function renderProgress(busy){
  const importing=busy==='youtube'||busy==='download'
  const active=importing||busy==='analyze'||busy==='analysis'
  $('jobProgress').hidden=!active
  $('transport').hidden=active
  if(!active)return
  const {elapsed=0,steps}=state.progress||{}
  $('jobTitle').textContent=importing?'YouTube import':'Detecting dialogue'
  $('jobElapsed').textContent=timestamp(elapsed)+' elapsed'
  const initial=importing?'Checking YouTube video':'Starting dialogue detection'
  set('jobSteps',(steps||[{label:initial}]).map(({label,detail,percent})=>{
    const measured=Number.isFinite(percent)
    return '<div><div class="jobRow"><span>'+esc(label)+'</span><span>'+
      (detail?'<small>'+esc(detail)+'</small>':'')+(measured?'<strong>'+percent+'%</strong>':'')+
      '</span></div><progress max="100" aria-label="'+esc(label)+'"'+
      (measured?' value="'+percent+'"':'')+'></progress></div>'
  }).join(''))
}

async function request(op,data={},file){
  const headers={'X-Dub':'1'}
  const body=JSON.stringify({rev:state.rev,scriptVersion:state.scriptVersion,...data})
  if(file)headers['X-Meta']=body.replace(/[^\x20-\x7e]/g,c=>'\\u'+c.charCodeAt(0).toString(16).padStart(4,'0'))
  const res=await fetch('/api/editor/'+op,{method:'POST',headers,body:file||body,
    mode:'same-origin',credentials:'same-origin',redirect:'error',cache:'no-store'})
  const result=await res.json().catch(()=>{throw Error('Could not read the server response.')})
  if(!res.ok)throw Error(result.error||'Could not update your draft.')
  return result
}

async function api(op,data,file){
  if(waiting)throw Error('Wait for the current change to finish.')
  clearTimeout(pollTimer)
  waiting=op
  if(session&&session.mode!=='idle')session.cancel()
  if(op!=='state')render()
  if(op==='youtube'||op==='analyze')$('jobProgress').scrollIntoView({block:'nearest'})
  try{
    const result=await request(op,data,file)
    if(result.choices){
      modal('Choose a clip','<div class="list">'+result.choices.map((name,i)=>button('pick'+i,esc(name))).join('')+'</div>')
      result.choices.forEach((_,i)=>bind('pick'+i,()=>{
        close()
        return api('pack',{stage:result.stage,choice:i})
      }))
    }else if(op==='export'){
      const a=document.createElement('a')
      a.href='/media/'+encodeURIComponent(result.file)
      a.download=state.clip.name.replace(/[^\w .-]/g,'_')+'.zip'
      document.body.append(a)
      a.click()
      a.remove()
      toast('To play, choose Find clips and upload the ZIP.')
    }else{
      const update=result.ok?await request('state'):result
      const previous=state.busy
      state={...state,...update}
      if(previous&&!state.busy&&!state.analysisError){
        if(previous==='analysis')toast('Dialogue detected. Review the lines and speakers.')
        if(previous==='download')toast('Video ready to preview.')
      }
    }
  }finally{
    waiting=''
    render()
    if(state.busy)pollTimer=setTimeout(()=>api('state').catch(error),750)
  }
}

function render(){
  const clip=state.clip
  const busy=state.busy||waiting
  renderProgress(busy)
  const disabled=!!busy||state.rev==null
  for(const id of ['upload','youtube','openPack','demo'])$(id).disabled=disabled
  $('clearDraft').disabled=disabled||!clip
  const ready=state.roles.length>0&&state.roles.every(r=>r.lines.length)
  $('exportDraft').disabled=disabled||!ready
  $('roleName').disabled=$('addRole').querySelector('button').disabled=disabled||!clip||state.roles.length>=64
  if(screen?.clip.file!==clip?.file){
    session?.dispose()
    screen?.dispose()
    screen=session=null
    playingLine=''
    if(clip){
      screen=new Screen($('screen'),clip,null,error)
      session=new Session(screen,render)
      setupPreview()
    }
  }
  $('previewBar').hidden=!clip
  $('previewSeek').disabled=disabled
  $('roleCount').textContent=state.roles.length+' / 64'
  set('stageTitle',clip?'<h2>'+esc(clip.name)+'</h2>':'')
  if(!clip){
    $('screen').innerHTML='<div class="empty">'+icon('movie')+'<h3>Start a new clip</h3><p>Choose a video or open an existing pack.</p></div>'
    set('script','<h3>Dialogue</h3><p class="sub">Once you have a video, detect lines or enter them by hand.</p>')
  }else renderScript()
  renderRoles(disabled)
  const playing=session&&session.mode!=='idle'
  let html=''
  if(busy)html=$('transport').hidden?'':'<div class="status">'+(tasks[busy]||'Saving changes...')+'</div>'
  else if(state.rev==null)html=button('retry','Retry opening draft','cyan')
  else{
    if(state.analysisError)html+='<p class="status rec">'+esc(state.analysisError)+'</p>'
    if(clip)html+=button('preview',playing?'Pause preview':'Preview video','cyan',playing?'stop':'play')+
      '<small>'+(ready?'Export a ZIP to use in Find clips or reopen here.':'Give every role at least one line to enable export.')+'</small>'
  }
  set('transport',html)
  bind('retry',()=>api('open'))
  bind('preview',()=>{
    if(playing)return session.cancel()
    const position=playingLine||screen.ended?0:screen.time
    playingLine=''
    screen.range()
    return session.run('preview',position)
  })
}

function renderRoles(disabled){
  set('roles',state.roles.map(r=>'<div class="item">'+
    (r.portrait?'<img class="rolePortrait" src="/media/'+encodeURIComponent(r.portrait)+'" alt="">':'')+
    '<div><b>'+esc(r.name)+'</b><small>'+r.lines.length+(r.lines.length===1?' line':' lines')+'</small></div>'+
    button('rename'+r.id,'Rename','mini','',disabled)+button('delete'+r.id,'Delete','mini','',disabled)+'</div>').join(''))
  for(const r of state.roles){
    bind('rename'+r.id,()=>{
      modal('Rename role','<label for="newName">Role name</label><input id="newName" maxlength="24">'+button('rename','Save','yellow'))
      $('newName').value=r.name
      $('newName').select()
      bind('rename',async()=>{await api('rename',{role:r.id,name:$('newName').value});close()})
    })
    bind('delete'+r.id,()=>confirmAction('Delete role?','Remove '+esc(r.name)+' and all their lines?',()=>api('delete',{role:r.id})))
  }
}

$('addRole').onsubmit=e=>{
  e.preventDefault()
  api('add',{name:$('roleName').value}).then(()=>{$('roleName').value=''}).catch(error)
}
function replaceDraft(fn){
  if(!state.clip)return fn()
  confirmAction('Replace draft?','This will discard your current clip and script. Export first to keep them.',fn)
}
bind('clearDraft',()=>replaceDraft(()=>api('clear')))
bind('exportDraft',()=>api('export'))
bind('upload',()=>importClip(false))
bind('youtube',()=>importClip(true))
bind('demo',()=>replaceDraft(()=>api('demo')))
bind('openPack',()=>$('packFile').click())
$('packFile').onchange=()=>{
  const file=$('packFile').files[0]
  $('packFile').value=''
  if(!file)return
  if(file.size>1024**3)return toast('Choose a pack up to 1 GiB.')
  replaceDraft(()=>api('pack',{name:file.name.slice(0,24)},file))?.catch(error)
}
document.querySelectorAll('[data-icon]').forEach(e=>e.innerHTML=icon(e.dataset.icon))
api('open').catch(error)
