import {setupNames} from './names.js'
import {ClipFeed,selectClips,cachedPages,choicerLink,voicerPacksLink,duboffLink,countLabel} from './clips.js'
import {workshopLink,manifestDexUrl} from './workshop.js'
import {icon,face} from './art.js'
import {Screen,Session,microphone,micConstraints,micEffects,micInput,micVolume,release} from './media.js'

import {$,esc,toast,error,bind,set,button,modal,close,confirmAction,timestamp} from './ui.js'
const gameName=$('brand').content
const mixFilename=$('brand').dataset.download
const sleep=ms=>new Promise(r=>setTimeout(r,ms))
let auth=JSON.parse(sessionStorage.getItem('room')||'null')
let state, screen, session, selected, sound=localStorage.muted!=='yes', ctx
let avatar=Number(localStorage.avatar||0),joining=false,pollTimer,clock=0,samples=[]
let sending=false, screenKey='', playKey='', studioKey='',guide=false
let account=null
const host=()=>auth?.me===state?.host
const now=()=>Date.now()/1000+clock
const roomCode=new URL(location.href).searchParams.get('room')
function audioToggle(){
  $('sound').innerHTML=icon(sound?'sound':'mute')
  $('sound').ariaLabel=sound?'Mute sound effects':'Enable sound effects'
}
function chirp(){
  if(!sound||!window.AudioContext||session?.mode==='record')return
  ctx ||= new AudioContext()
  const o=ctx.createOscillator(),g=ctx.createGain(),t=ctx.currentTime
  o.connect(g);g.connect(ctx.destination)
  o.frequency.value=420;o.frequency.exponentialRampToValueAtTime(815,t+.065)
  g.gain.value=.065;g.gain.exponentialRampToValueAtTime(.001,t+.11)
  o.start();o.stop(t+.12)
}
document.addEventListener('click',e=>{if(e.target.closest('button'))chirp()})
bind('sound',()=>{sound=!sound;localStorage.muted=sound?'no':'yes';audioToggle()})
audioToggle()
document.querySelectorAll('[data-icon]').forEach(e=>e.innerHTML=icon(e.dataset.icon))
bind('help',()=>{
  modal('How to play',`
    <p><b>Start a lobby</b>Pick a name and share the five-character code. Friends can join from the same game server.</p>
    <p><b>Vote for a clip</b>Everyone can add clips and vote. The last vote locks in the winner. The host breaks ties.</p>
    <p><b>Choose roles</b>Claim one or more voices, or vote for random roles. When more than half the lobby votes yes, everyone gets shuffled, including players who claimed roles. The host starts dubbing after casting.</p>
    <p><b>Give it a voice</b>Play the original line as often as you like. Record, review and redo your own version before keeping each take.</p>
    <p><b>Watch together</b>Once every role is in, tap Ready. The premiere starts two seconds after everyone is ready.</p>
    `+button('gotIt','Got it!','yellow'))
  bind('gotIt',close)
})
function micTest(){
  let stream,context,source,loop
  const switches=micEffects.map(({key,label,hint})=>`
    <label class="micOption">
      <span><strong id="${key}Label">${label}</strong><small id="${key}Hint">${hint}</small></span>
      <input type="checkbox" role="switch" id="${key}" aria-labelledby="${key}Label" aria-describedby="${key}Hint" disabled>
    </label>`).join('')
  function stopTest(){
    cancelAnimationFrame(loop)
    source?.close()
    release(stream)
  }
  modal('Mic settings',`
    <select aria-label="Microphone" id="micDevice" hidden></select>
    <div><p id="micInfo" role="status">Allow microphone access in your browser.</p>
      <meter aria-label="Microphone level" id="volume" min="0" max="1" value="0"></meter></div>
    <div><label class="row" for="micGain">Mic input volume <output id="gainValue" for="micGain"></output></label>
      <input id="micGain" type="range" min="0" max="200" step="1">
      <small>100% is the original level. Higher levels may distort loud voices.</small></div>
    <div class="micOptions">${switches}</div>
    <small>Settings are saved in this browser. The mic test stays on your device.</small>
    ${button('done','Done','cyan')}`,()=>{
      stopTest()
      context?.close()
    })
  bind('done',close)
  const info=$('micInfo'), picker=$('micDevice'), volume=$('volume')
  const gain=$('micGain')
  gain.value=micVolume()
  $('gainValue').textContent=gain.value+'%'
  gain.oninput=()=>{
    localStorage.setItem('dubMic.volume',gain.value)
    $('gainValue').textContent=gain.value+'%'
    if(source)source.gain.gain.value=gain.valueAsNumber/100
  }
  const controls=micEffects.map(effect=>({...effect,input:$(effect.key),note:$(effect.key+'Hint')}))
  function showSettings(track){
    const requested=micConstraints()
    const actual=track?.getSettings?.()||{}
    const capabilities=track?.getCapabilities?.()||{}
    for(const {key,input,note,hint} of controls){
      const values=capabilities[key]
      const fixed=Array.isArray(values)&&(!values.includes(false)||!values.some(Boolean))
      const supported=key in requested
      input.checked=supported&&Boolean(actual[key]??requested[key])
      input.disabled=!supported||fixed
      if(!supported)note.textContent='Unavailable in this browser.'
      else if(fixed)note.textContent='Controlled by this microphone.'
      else if(key in actual&&input.checked!==requested[key])note.textContent='The browser kept this '+(input.checked?'on.':'off.')
      else note.textContent=hint
    }
    return actual.deviceId
  }
  async function startTest(){
    // Reopen the input with the same constraints a new take will use.
    stopTest()
    picker.disabled=true
    for(const {input} of controls)input.disabled=true
    volume.value=0
    try{
      stream=await microphone()
      if(!info.isConnected){release(stream);return}
      const devices=(await navigator.mediaDevices.enumerateDevices()).filter(d=>d.kind==='audioinput')
      if(!info.isConnected)return
      picker.replaceChildren(...devices.map((d,i)=>new Option(d.label||'Microphone '+(i+1),d.deviceId)))
      picker.hidden=!devices.length
      picker.value=showSettings(stream.getAudioTracks()[0])||devices[0]?.deviceId
      context ||= new AudioContext()
      source=micInput(context,stream)
      info.textContent='Speak to check your microphone level.'
      const tick=()=>{
        volume.value=Math.min(1,source.level()*4)
        loop=requestAnimationFrame(tick)
      }
      tick()
    }catch(e){
      stopTest()
      showSettings()
      info.textContent=e.message
    }finally{
      picker.disabled=false
    }
  }
  picker.onchange=()=>{localStorage.dubMic=picker.value;startTest()}
  for(const {key,input} of controls){
    input.onchange=()=>{
      localStorage.setItem('dubMic.'+key,input.checked?'on':'off')
      startTest()
    }
  }
  showSettings()
  return startTest()
}
bind('check',micTest)
function drawAvatar(){$('avatar').innerHTML=face(avatar)+icon('dice')}
bind('avatar',()=>{avatar=(avatar+1+Math.floor(Math.random()*7))%8;localStorage.avatar=avatar;drawAvatar()})
drawAvatar()
const names=setupNames($('name'),$('packName'),data=>accountRequest('display-name',data),error)
bind('shuffleName',names.shuffle)
bind('shufflePackName',names.shuffle)
function joinMode(on){
  joining=on
  $('create').hidden=on
  $('back').hidden=$('codeField').hidden=!on
  $('code').required=on
  $('join').type=on?'submit':'button'
  if(on)($('name').value?$('code'):$('name')).focus()
}
$('join').onclick=e=>{if(!joining){e.preventDefault();joinMode(true)}}
bind('back',()=>joinMode(false))
if(roomCode&&!auth){$('code').value=roomCode;joinMode(true)}

async function api(op,data={},blob=null,forCode=auth?.code){
  const headers={'X-Dub':'1'}
  if(auth?.key&&forCode===auth.code)headers['X-Player']=auth.key
  data.rev=state?.rev
  const previous=state
  if(op==='state')data.scriptVersion=previous?.scriptVersion
  let body=JSON.stringify(data)
  if(blob){
    headers['X-Meta']=body.replace(/[^\x20-\x7e]/g,c=>'\\u'+c.charCodeAt(0).toString(16).padStart(4,'0'))
    body=blob
  }
  const t=Date.now()
  const res=await fetch('/api/'+(forCode?forCode+'/':'')+op,{method:'POST',body,headers,keepalive:op==='display-name',mode:'same-origin',credentials:'same-origin',redirect:'error',cache:'no-store'})
  const result=await res.json().catch(()=>({error:'Server error. Check the upload limit and connection.'}))
  if(!res.ok){
    if((res.status===403||res.status===401)&&op==='state')home(result.error)
    throw Error(result.error)
  }
  if(result.now&&auth?.code===forCode){
    const end=Date.now()
    samples.push({ms:end-t,diff:result.now-(t+end)/2000})
    samples=samples.slice(-20)
    clock=samples.reduce((best,x)=>x.ms<best.ms?x:best).diff
    if(!state||state.now<result.now){
      if(state&&$('dialog').open&&(state.phase!==result.phase||state.rev!==result.rev))close()
      if(!result.peaks)result.peaks=previous.peaks
      if(!result.roles)result.roles=previous.roles
      const wasVoting=votingOpen()
      state=result
      if(view==='discover'&&wasVoting&&!votingOpen()){
        history.replaceState(null,'','/')
        showPage('')
      }else render()
    }
  }
  return result
}
async function poll(){
  clearTimeout(pollTimer)
  if(!auth)return
  try{await api('state')}catch(e){error(e)}
  if(auth)pollTimer=setTimeout(poll,state?.phase==='ready'?400:950)
}
function home(message){
  if(message)sessionStorage.roomNotice=message
  sessionStorage.removeItem('room')
  history.replaceState(null,'','/')
  location.reload()
}
$('entry').onsubmit=async e=>{
  e.preventDefault()
  const code=$('code').value.trim().toUpperCase()
  if($('name').disabled)return toast('Loading your name...')
  if(joining&&!/^[A-Z0-9]{5}$/.test(code))return toast('Enter a five-character lobby code.')
  $('create').disabled=$('join').disabled=true
  try{
    const name=await names.forLobby()
    auth=await api(joining?'join':'create',{name,avatar},null,joining?code:null)
    sessionStorage.room=JSON.stringify(auth)
    history.replaceState(null,'','/')
    await poll()
  }catch(e){error(e)}
  finally{$('create').disabled=$('join').disabled=false}
}

function votingOpen(){
  return state?.selecting&&!state.winner&&!state.tied?.length
}
function renderBallot(){
  const {options,votes,tied,winner,players,busy,choiceStage,importFailed}=state
  const chosen=options.find(x=>x.option===winner)
  const mine=votes[auth.me],total=Object.keys(votes).length
  const tie=tied.length>1
  const title=chosen?'Clip locked in':tie?'It&#8217;s a tie!':'Vote for a clip'
  let hint=options.length?'Vote for a clip or add your own. You can switch until everyone has voted. The host breaks ties.':
    'Use Find clips to add the first choice. Everyone in the lobby can suggest a clip.'
  if(tie)hint=host()?'Pick one of the tied clips to lock it in.':'Waiting for the host to choose between the tied clips.'
  if(chosen)hint=busy?'Preparing the winning pack&hellip;':importFailed?'This pack couldn&#8217;t be imported. '+(host()?'Retry or reopen voting.':'Waiting for the host.') :
    choiceStage?(host()?'Choose a clip from the winning pack.':'The host is choosing a clip from the winning pack.'):'Preparing the winning pack&hellip;'
  else if(busy)hint='Checking the uploaded pack&hellip;'
  const cards=options.filter(x=>!chosen||x===chosen).map(item=>{
    const id=item.option,selected=mine===id,finalist=tied.includes(id)
    const count=Object.values(votes).filter(v=>v===id).length
    const by=players.find(p=>p.id===item.by)
    const tag=item.source?sources[item.source]:'In lobby'
    const art=item.preview?'<img loading="lazy" referrerpolicy="no-referrer" src="'+esc(item.preview)+'" alt="">':icon('movie')
    const credit=by?'Added by '+esc(by.name):item.duration?timestamp(item.duration):item.by?'Lobby pick':'Suggested'
    const remove=id!=='current'&&(host()||item.by===auth.me)&&!chosen&&!tie
    const action=tie?(finalist&&host()?button('decide'+id,'Lock in','yellow','check',busy):''):
      chosen?'':button('vote'+id,selected?'Your vote':mine?'Switch vote':'Vote',selected?'cyan':'yellow',selected?'check':'',!!busy||selected)
    return '<article class="nominee'+(selected?' selected':'')+(finalist?' finalist':'')+'">'+
      '<div class="nomineeArt">'+art+'<b>'+count+(count===1?' vote':' votes')+'</b></div>'+
      '<div class="nomineeBody"><small>'+esc(tag)+' &middot; '+credit+'</small><h3>'+esc(item.title)+'</h3>'+
      (item.variant?'<small>'+esc(item.variant)+'</small>':'')+clipStats(item)+
      (finalist?'<strong class="tieLabel">Tied for first</strong>':'')+
      '<div class="pills">'+action+(remove?button('withdraw'+id,'Remove','text','',busy):'')+'</div></div></article>'
  }).join('')
  let more=''
  if(chosen&&host()&&!busy){
    if(choiceStage)more='<div class="clipChoices">'+choiceStage.choices.map((name,i)=>button('choose'+i,'<span>'+esc(name)+'</span>'+clipStats(choiceStage.choiceCounts[i]))).join('')+'</div>'
    if(importFailed){
      const steam=['5099290','5259730'].includes(chosen.source)
      more=(steam?steamPanel(chosen):'')+button('retryPack','Retry import','yellow')
    }
  }
  set('shortlist','<div class="row ballotHead"><div><small>STEP 1 OF 3 &nbsp; / &nbsp; LOBBY</small><h2>'+title+'</h2></div>'+
    (votingOpen()?button('findForVote','Find clips','yellow','search'):'')+'</div>'+
    '<div class="voteProgress" role="status"><div class="row"><strong>'+total+' of '+players.length+' voted</strong>'+
    '<progress max="'+players.length+'" value="'+total+'"></progress></div><p>'+hint+'</p></div>'+
    '<div class="voteGrid">'+cards+'</div>'+more+
    (host()&&!busy&&(chosen||tie)?button('reopenVote','Reopen voting','glass'):''))
  bind('findForVote',()=>navigate('discover'))
  for(const {option} of options){
    bind('vote'+option,()=>api('vote',{option}))
    bind('decide'+option,()=>api('break-tie',{option}))
    bind('withdraw'+option,()=>api('withdraw',{option}))
  }
  bind('reopenVote',()=>api('revote'))
  bind('retryPack',()=>api('retry-pack'))
  if(!chosen||!host()||busy)return
  const finish=async(data,blob)=>{
    try{await api('pack',{...data,winner},blob)}
    finally{await api('state')}
  }
  choiceStage?.choices.forEach((_,i)=>bind('choose'+i,()=>finish({stage:choiceStage.stage,choice:i})))
  if($('workshopZip')){
    const picker=$('workshopZip')
    bind('pickZip',()=>picker.click())
    picker.onchange=()=>{
      const file=picker.files[0]
      picker.value=''
      if(!file)return
      if(!/\.zip$/i.test(file.name)||file.size<1||file.size>1024**3)return toast('Choose a nonempty ZIP up to 1 GiB.')
      finish({name:chosen.id},file).catch(error)
    }
  }
}

function render(){
  if(view&&!['lobby','finished'].includes(state.phase)){
    history.replaceState(null,'','/')
    showPage('')
    return
  }
  if(state.phase!=='playing')playKey=''
  if(view){renderDestination();return}
  $('welcome').hidden=true
  document.body.className=''
  $('game').hidden=$('roombar').hidden=false
  set('invite',icon('copy')+'Lobby '+esc(auth.code))
  bind('invite',async()=>{
    const link=location.origin+'/?room='+auth.code
    try{await navigator.clipboard.writeText(link);toast('Invite link copied! Code: '+auth.code)}
    catch{modal('Invite friends','<input readonly value="'+esc(link)+'">')}
  })
  const {phase,roles,players,clip,rev,mix}=state
  const isHost=host(),lobby=phase==='lobby'
  $('browse').classList.toggle('lobbyBrowse',lobby)
  $('gameStage').hidden=$('cast').hidden=!!state.selecting
  $('shortlist').hidden=!state.selecting
  const concealed=state.selecting||phase==='mixing'||phase==='error'||(lobby&&!isHost)||(phase==='recording'&&!roles.some(r=>r.owner===auth.me&&!r.done))
  const key=[!!state.selecting,rev,mix,concealed,concealed&&phase].join('-')
  if(key!==screenKey){
    screenKey=key
    session?.dispose();session=null;selected=null
    screen?.dispose();screen=null
    if(state.selecting)$('screen').replaceChildren()
    else if(phase==='mixing'||phase==='error')$('screen').innerHTML='<div class="empty">'+icon('movie')+'<h3>Premiere</h3></div>'
    else if(concealed)$('screen').innerHTML='<div class="empty">'+icon('mic')+'<h3>'+(lobby?'Choose your roles':'In the studio')+'</h3><p>'+(lobby?'You’ll see your lines when recording starts.':'The full clip plays at the premiere.')+'</p></div>'
    else if(clip)screen=new Screen($('screen'),clip,mix,error)
    else $('screen').innerHTML='<div class="empty">'+icon('movie')+'<h3>No clip yet</h3><p>'+(isHost?'Use Find clips to add a scene.':'Waiting for the host to pick a clip.')+'</p></div>'
  }
  const names={lobby:'Choose your roles',recording:'Recording studio',mixing:'Mixing voices',ready:'Premiere',playing:'Now showing',finished:'That’s a wrap!',error:'Mix interrupted'}
  const heading=names[phase]
  if(phase!=='recording'||concealed)set('stageTitle','<div class="row"><div>'+(lobby?'<small>STEP 2 OF 3 &middot; CASTING</small>':'')+'<h2>'+heading+'</h2></div>'+(clip?'<small>'+esc(clip.name)+' · '+timestamp(clip.duration)+'</small>':'')+(clip&&lobby?clipStats({roleCount:roles.length,lineCount:roles.reduce((n,r)=>n+r.lines.length,0)}):'')+'</div>')
  set('crew','<div class="row"><h3>Players</h3><b>'+players.length+' / 12</b></div><div class="list">'+players.map(p=>
    '<div class="item">'+face(p.avatar)+'<div><strong>'+esc(p.name)+'</strong>'+(p.id===auth.me?' (you)':'')+
    '<small>'+[p.id===state.host?'Host':'',!p.online?'Offline':state.selecting?(state.votes[p.id]?'Voted':'Choosing'):state.randomVotes?.includes(p.id)?'Voted random':phase==='ready'?(p.ready?'Ready':'Getting ready'):roles.some(r=>r.owner===p.id)?'':lobby?'':'Audience'].filter(Boolean).join(' · ')+'</small></div>'+
    (isHost&&p.id!==auth.me?'<button class="icon" aria-label="Remove player" id="kick'+p.id+'">'+icon('close')+'</button>':'')+'</div>'
  ).join('')+'</div>')
  for(const p of players)bind('kick'+p.id,()=>confirmAction('Remove player?','Remove '+esc(p.name)+' from the lobby?',()=>api('kick',{id:p.id})))
  const takeover=!players.find(p=>p.id===state.host)?.online
  set('foot',button('leave','Leave lobby','mini glass')+(takeover?button('takeover','Become host','mini glass'):'')+
    (isHost&&!lobby&&phase!=='finished'?button('reset','Back to lobby','mini glass'):''))
  bind('leave',()=>confirmAction('Leave lobby?','Unsubmitted takes will be lost.',async()=>{await api('leave');home()}))
  bind('takeover',()=>api('takeover'))
  bind('reset',()=>confirmAction('Back to lobby?','This clears all takes and the current mix for everyone.',()=>api('reset')))
  $('lineProgress').hidden=phase!=='recording'
  if(phase==='recording')renderLineProgress(players,roles)
  if(state.selecting)return renderBallot()
  set('shortlist','')
  updateStudio()
}
function renderLineProgress(players,roles){
  const totals=new Map(players.map(p=>[p.id,{done:0,total:0}]))
  for(const role of roles){
    const count=totals.get(role.owner)
    if(!count)continue
    count.total+=role.lines.length
    for(const line of role.lines)if(line.done)count.done++
  }
  set('lineProgress',players.map(p=>{
    const {done,total}=totals.get(p.id)
    const label=esc(p.name)+(p.id===auth.me?' (you)':'')
    return '<div class="lineCount'+(total&&done===total?' complete':'')+'"><div class="row"><strong>'+
      label+'</strong><span>'+(total?done+' / '+total:'Audience')+'</span></div>'+
      (total?'<progress aria-label="'+label+' lines kept" value="'+done+'" max="'+total+'"></progress>':'')+
      (!p.online?'<small>Offline</small>':'')+'</div>'
  }).join(''))
}
function renderRoleVote(){
  const {players,roles,randomVotes,shuffleCount}=state
  const voted=randomVotes.includes(auth.me)
  const needed=Math.floor(players.length/2)+1
  const mine=roles.filter(r=>r.owner===auth.me).map(r=>esc(r.name))
  const result=shuffleCount?'<small class="shuffleResult" role="status">Shuffle #'+shuffleCount+
    (mine.length?' &middot; Your roles: '+mine.join(', '):' &middot; No role assigned to you')+'</small>':''
  set('roleVote','<div class="row"><strong>Random roles</strong><b>'+randomVotes.length+' / '+needed+' votes</b></div>'+
    '<small>A majority reshuffles every role, including claimed roles, to balance line counts.</small>'+
    button('randomVote',voted?'Undo vote':'Vote for random roles',voted?'cyan':'','dice',state.busy)+result)
  $('randomVote').setAttribute('aria-pressed',String(voted))
  bind('randomVote',()=>api('random-vote',{enabled:!voted,shuffleCount}))
}
function renderCast(){
  const {roles,phase,clip,players}=state
  const lobby=phase==='lobby'
  const shuffleCount=state.shuffleCount
  $('roleVote').hidden=!lobby||!state.canShuffle
  if(!$('roleVote').hidden)renderRoleVote()
  const count=roles.filter(r=>r.done||lobby&&r.owner).length
  $('roleCount').textContent=count+' / '+roles.length+(lobby?' cast':' done')
  set('roles',roles.map(r=>{
    const mine=r.owner===auth.me,owner=players.find(p=>p.id===r.owner)
    const claim=lobby&&!state.busy&&!r.done&&(!owner||mine)
    const open=phase==='recording'&&!r.done&&!owner
    const title='<strong>'+esc(r.name)+'</strong>'
    const portrait=r.portrait?'<img class="rolePortrait" alt="" src="/media/'+encodeURIComponent(r.portrait)+'" style="border-color:'+esc(r.color||'var(--ink)')+'">':''
    return '<div class="item">'+portrait+'<div>'+title+'<small>'+esc(owner?.name|| (r.done?'Submitted':'Open'))+(mine?' (you)':'')+' · '+r.lines.length+(r.lines.length===1?' line':' lines')+'</small></div>'+
      (r.done?'<b class="success">Done</b>':open?button('pickup'+r.id,'Take over','mini cyan'):claim?button('claim'+r.id,mine?'Release':'Claim',mine?'mini':'cyan mini'):'')+
      '</div>'
  }).join('')||'<p class="sub">'+(clip?'No roles in this clip. Choose a prepared pack.':'Choose a clip to get started.')+'</p>')
  for(const r of roles){
    bind('claim'+r.id,()=>api('claim',{role:r.id,shuffleCount}))
    bind('pickup'+r.id,()=>api('pickup',{role:r.id}))
  }
  const missing=roles.some(r=>!r.lines.length)
  set('start',lobby?(host()?button('record','Start dubbing','yellow','mic',!roles.length||missing||count!==roles.length||state.busy)+(missing?'<small>Choose a pack with dialogue for every role.</small>':''):'<small>Waiting for the host to start dubbing.</small>'):'')
  bind('record',()=>api('record',{shuffleCount}))
}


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
    video.currentTime=t
    refresh()
  }
  refresh()
}

function mixDownload(mix){
  return '<a class="btn" download="'+esc(mixFilename)+'" href="/media/'+encodeURIComponent(mix)+'">'+icon('download')+'Download MP4</a>'
}
function updateStudio(){
  const {clip,phase,roles,rev,busy,players,mix}=state
  const mine=allLines().filter(x=>x.owner===auth.me&&!x.done)
  const current=phase==='recording'&&(mine.find(x=>x.id===selected)||mine[0])
  const lobbyPreview=phase==='lobby'&&host()&&!!screen
  $('previewBar').hidden=!lobbyPreview
  const key=[phase,screenKey,current?.id].join('/')
  if(studioKey!==key){
    studioKey=key
    session?.dispose()
    session=null
    if(current){
      if(!document.body.classList.contains('booth'))window.scrollTo(0,0)
      selected=current.id
      screen.range(current.start,current.end)
      screen.cue(true).catch(error)
    }else screen?.range()
    if(screen&&['lobby','recording'].includes(phase))session=new Session(screen,updateStudio)
    if(lobbyPreview)setupPreview()
    else{
      $('previewSeek').oninput=null
      if(screen)screen.video.ontimeupdate=null
    }
    if(phase!=='playing')playKey=''
  }
  document.body.classList.toggle('booth',!!current)
  $('reference').hidden=!current
  if(current){renderBooth(current,mine);return}
  renderCast()
  const row=html=>'<div class="actions">'+html+'</div>'
  const status=(msg,style='')=>'<div class="status '+style+'">'+msg+'</div>'
  let html=''
  if(lobbyPreview&&session.mode==='preview'){
    html=row(button('stop','Pause preview','cyan'))
  }else if(session&&session.mode!=='idle'){
    html=status(session.message,session.mode==='record'?'rec':'live')+row(
      (session.mode==='record'?button('end','Finish take','yellow','stop'):'')+button('stop',session.mode==='preview'||session.mode==='review'?'Stop':'Cancel','','close'))
  }else if(phase==='lobby'){
    if(busy)html=status(busy==='pack'?'Checking the pack and preparing the clip...':busy==='analysis'?'Listening for voices and transcribing lines…':busy==='download'?'Downloading and preparing your video…':'Importing your video…')
    else{
      if(clip&&host())html=row(button('preview',screen.time>0&&!screen.ended?'Resume preview':'Preview video','cyan','play'))+(clip.backing?'<small>Backing track included in the final dub.</small>':'')
      if(host()&&state.analysisError)html+=status(esc(state.analysisError),'rec')
      if(host()&&!roles.some(r=>r.done||r.lines.some(x=>x.done)))html+=row(button('revote','Reopen voting','glass'))
    }
  }else if(phase==='recording'){
    const lines=roles.flatMap(r=>r.lines)
    const open=roles.some(r=>!r.done&&!r.owner)
    html=status(lines.filter(x=>x.done).length+' of '+lines.length+' lines kept. '+
      (open?'A player left. Take over an open role to finish the scene.':'Waiting for the remaining voices.'))
  }else if(phase==='mixing')html=status('Combining everyone’s voices…')
  else if(phase==='error')html=status('Could not combine the recordings.')+(host()?button('retry','Retry mix','yellow'):'')
  else if(phase==='ready'){
    const ready=players.find(p=>p.id===auth.me)?.ready
    const count=players.filter(p=>p.ready).length
    html='<progress aria-label="Players ready to watch" max="'+players.length+'" value="'+count+'"></progress>'+
      status(count+' of '+players.length+' ready · The show starts when everyone is ready.')+
      (ready?status('You’re ready! Keep this tab open.','live'):button('ready','Ready to watch','big yellow','play'))
  }else if(phase==='playing'){
    if(playKey!==state.start){
      playKey=state.start
      set('transport','<div class="status live" id="countdown"></div>'+
        '<div><div class="row"><span id="premiereTime">0:00</span><span>'+timestamp(clip.duration)+'</span></div>'+
        '<progress id="premiereBar" aria-label="Premiere playback" value="0" max="'+clip.duration+'"></progress></div>'+button('resume','Join playback','yellow','play'))
      $('resume').insertAdjacentHTML('afterend',mixDownload(mix))
      $('resume').hidden=true
      premiere(playKey)
    }
    return
  }else if(phase==='finished'){
    html=row(mixDownload(mix)+
      (host()?button('replay','Replay together','cyan')+button('newround','New round','yellow'):''))
  }
  if(mix&&phase!=='finished')html+=mixDownload(mix)
  set('transport',html)
  bind('revote',()=>confirmAction('Reopen voting?','Everyone will vote again and claimed roles will be released.',()=>api('revote')))
  bind('preview',()=>{
    const position=screen.ended?0:screen.time
    screen.range()
    return session.run('preview',position)
  })
  bind('stop',()=>session.cancel())
  bind('retry',()=>api('retry'))
  bind('ready',async()=>{
    const b=$('ready')
    b.disabled=true
    b.textContent='Loading…'
    try{await screen.unlock();await api('ready')}
    finally{if(b.isConnected){b.disabled=false;b.textContent='Ready to watch'}}
  })
  bind('replay',()=>api('replay'))
  bind('newround',()=>api('reset'))
}
async function premiere(start){
  const player=screen
  const seconds=()=>now()-start
  const countdown=$('countdown')
  while(seconds()<0&&playKey===start){
    countdown.textContent='Premiere in '+Math.ceil(Math.min(start-state.now,-seconds()))+'…'
    await sleep(32)
  }
  if(playKey!==start)return
  const resume=$('resume')
  const run=async()=>{
    if(playKey!==start)return
    countdown.textContent='Playing together'
    resume.hidden=true
    const bar=$('premiereBar'),time=$('premiereTime')
    try{await player.premiere(seconds,t=>{
      bar.value=t
      time.textContent=timestamp(t)
    })}
    catch(e){if(playKey===start){resume.hidden=false;countdown.textContent='Tap to sync with the group.'}}
  }
  resume.onclick=run
  await run()
}
function accountRequest(action,data={}){
  return api(action,data,null,'account')
}
function showAccount(user,displayName){
  account=user
  $('account').innerHTML=icon('account')+(user?'Profile':'Sign in')
  $('account').title=user?'Signed in as '+user.name:'Sign in or create an account'
  $('shuffleName').disabled=$('shufflePackName').disabled=false
  return names.restore(user,displayName)
}
async function loadAccount(){
  await names.save()
  const {user,displayName}=await accountRequest('me')
  await showAccount(user,displayName)
}
function signIn(register=false){
  const title=register?'Create account':'Sign in'
  $('profilePage').innerHTML=`
    <div class="pageTitle"><h1>Profile</h1><p>Save your recordings, follow your stats and replay past dubs.</p></div>
    <div class="card authPanel stack"><div class="pills">
    ${button('loginTab','Sign in',register?'':'cyan')}${button('registerTab','Create account',register?'cyan':'')}</div>
    <form id="loginForm" method="post" class="stack">
      <div><label for="username">Username</label>
        <input id="username" autocomplete="username" minlength="3" maxlength="24" required>
        ${register?'<small>3–24 letters, numbers, underscores or hyphens.</small>':''}</div>
      <div><label for="password">Password</label>
        <input type="password" id="password" autocomplete="${register?'new-password':'current-password'}" minlength="8" maxlength="256" required>
        ${register?'<small>Use at least 8 characters. A unique passphrase or password manager works well.</small>':''}</div>
      ${button('authenticate',title,'yellow')}
    </form>
    <p class="sub">Guest play is available without an account. Sign in before keeping a take to save it.</p>
    ${button('continueGuest',auth?'Back to lobby':'Play as guest','')}</div>`
  bind('loginTab',()=>signIn(false))
  bind('registerTab',()=>signIn(true))
  bind('continueGuest',()=>navigate(''))
  $('username').focus()
  const form=$('loginForm')
  form.onsubmit=async event=>{
    event.preventDefault()
    $('authenticate').disabled=true
    try{
      if(!window.isSecureContext)throw Error('Use HTTPS or localhost to sign in.')
      const pending=accountRequest(register?'register':'login',{
        username:$('username').value.trim(),password:$('password').value
      })
      $('password').value=''
      const {user,displayName}=await pending
      await showAccount(user,displayName)
      if(auth)await api('attach')
      if(view==='profile')await library()
      toast('Signed in as '+user.name)
    }catch(e){
      if(form.isConnected)$('authenticate').disabled=false
      error(e)
    }
  }
}
function libraryDownload(item,base){
  const filename=(item.title+'-'+(item.role||'dub')).replace(/[^a-z0-9_-]+/gi,'-')+
    (item.kind==='video'?'.mp4':'-'+Math.floor(item.start*1000)+'.wav')
  return '<a href="'+base+item.id+'" class="btn mini" download="'+filename+'">'+icon('download')+'Download</a>'
}
function libraryDate(item){
  return new Date(item.created*1000).toLocaleString(undefined,{dateStyle:'medium',timeStyle:'short'})
}
function allLines(){
  return state.roles.flatMap(r=>r.lines.map(x=>({...x,role:r.id,owner:r.owner,name:r.name}))).sort((a,b)=>a.start-b.start)
}
function renderBooth(line,mine){
  const lines=allLines().filter(x=>x.owner===auth.me)
  const pos=mine.findIndex(x=>x.id===line.id)
  const n=lines.findIndex(x=>x.id===line.id)
  const idle=session.mode==='idle'&&!sending
  const recording=session.mode==='record'
  const take=!!session.blob
  set('stageTitle','<div class="row"><div><small>STEP 3 OF 3 &middot; RECORDING</small><button id="myLines" class="plain">Your lines ▾</button></div>'+
    '<div class="row"><span class="badge">'+esc(line.name)+' · '+(n+1)+'/'+lines.length+'</span>'+button('micSettings','Mic settings','mini','mic',!idle)+'</div></div>')
  bind('micSettings',micTest)
  const change=x=>{
    if(!idle||!x||x.id===selected)return
    const go=()=>{selected=x.id;updateStudio()}
    if(take)confirmAction('Switch lines?','Your unsubmitted recording will be discarded.',go)
    else go()
  }
  bind('myLines',()=>{
    if(!idle)return
    modal('Your lines','<div class="list">'+lines.map((x,i)=>button('go'+x.id,(i+1)+'. '+esc(x.text||x.name),x.done?'':x.id===line.id?'yellow':'',x.done?'check':'',x.done)).join('')+'</div>')
    for(const x of mine)bind('go'+x.id,()=>{close();change(x)})
  })
  const bars=lines.map(x=>'<i class="'+(x.id===selected?'here':x.done?'done':'')+'" style="left:'+100*x.start/state.clip.duration+'%;width:'+100*(x.end-x.start)/state.clip.duration+'%"></i>').join('')
  const refKey=[state.rev,line.id,guide,lines.length].join('-')
  if($('reference').dataset.key!==refKey){
    $('reference').dataset.key=refKey
    $('reference').innerHTML='<div class="timeline">'+bars+'</div><div class="signal"><div class="row"><strong class="waveKey">Original <em>Your mic</em></strong>'+
      '<div class="row">'+button('guide',guide?'Guide on':'Guide off','mini',guide?'sound':'mute')+'<span id="timer"></span></div></div>'+
      '<div id="wave"><canvas id="originalWave" aria-label="Original audio"></canvas>'+
      '<canvas id="takeWave" aria-label="Microphone audio"></canvas><i id="needle"></i></div></div>'
    const from=line.start*25
    const samples=state.peaks.slice(Math.floor(from),Math.ceil(line.end*25))
    const sorted=samples.filter(v=>v>0).sort((a,b)=>a-b)
    const scale=sorted[Math.floor(sorted.length*.98)]||1
    drawWave($('originalWave'),samples,scale,'#ad95d0',from%1)
  }
  drawWave($('takeWave'),session.liveTrace||session.trace,.24,'#56dfed')
  $('guide').disabled=!idle
  bind('guide',()=>{guide=!guide;session.guide=guide;renderBooth(line,mine);if(guide)toast('Use headphones to keep the guide out of your take.')})
  session.guide=guide
  const controls='<div class="deck">'+
    '<div>'+button('hear','','round','play',!idle)+'<b>Original <kbd>Space</kbd></b></div>'+
    '<div>'+button('recordLine','','round',(idle?'':'stop'),sending)+'<b>'+(idle?take?'Retake':'Record':recording?'Finish':'Stop')+' <kbd>R</kbd></b></div>'+
    '<div>'+button('reviewLine','','round',take?'play':'mute',!idle||!take)+'<b>My take</b>'+(take?'':'<span>No take yet</span>')+'</div></div>'
  set('transport','<div class="transcript"><i></i>'+esc(line.text||'Improvise this line')+'</div>'+
    '<div class="boothStatus" aria-live="polite">'+(sending?'Saving…':esc(session.message||''))+'</div>'+controls+
    '<div class="row lineNav">'+button('prev','Prev','plain','',!idle||pos===0)+
    (take?button('keep','Keep take','cyan','check',!idle):'<small>Listen, record, then keep your take.</small>')+
    button('skip','Skip','plain','',!idle||mine.length===1)+'</div>')
  $('recordLine').ariaLabel=idle?'Record this line':recording?'Finish take':'Cancel playback'
  $('hear').ariaLabel='Hear original'
  $('reviewLine').ariaLabel='Review my take'
  bind('prev',()=>change(mine[pos-1]))
  bind('skip',()=>change(mine[(pos+1)%mine.length]))
  bind('hear',()=>session.run('preview'))
  bind('reviewLine',()=>session.run('review'))
  bind('recordLine',()=>{
    if(recording)session.early=true
    else if(!idle)session.cancel()
    else return session.run('record')
  })
  bind('keep',async()=>{
    if(sending||session?.mode!=='idle'||!session.blob||selected!==line.id)return
    sending=true
    const rev=state.rev
    updateStudio()
    try{
      let failed
      try{
        await api('take',{role:line.role,line:line.id,offset:Math.round(session.offset*1000)/1000},session.blob)
      }catch(e){failed=e}
      // The connection can drop after the server has already kept this take.
      try{await api('state')}
      catch(e){
        if(failed)throw failed
        toast('Take saved. Waiting to reconnect.')
        return
      }
      if(failed&&state.rev===rev){
        const role=state.roles.find(r=>r.id===line.role)
        if(!role?.lines.some(x=>x.id===line.id&&x.done))throw failed
        toast('Take saved.')
      }
    }finally{sending=false;render()}
  })
}
// Both layers use 40 ms bins relative to the same video cue. Limit the
// number of painted columns even when a pack has a very long line.
function drawWave(canvas,values,scale,color,shift=0){
  const width=canvas.width=1200,height=canvas.height=200
  if(!values?.length)return
  const ctx=canvas.getContext('2d')
  ctx.fillStyle=color
  const count=screen.duration*25
  const stride=Math.max(1,Math.ceil(count/400))
  const step=width/count
  for(let i=0;i<values.length;i+=stride){
    let peak=0
    for(let j=i;j<Math.min(i+stride,values.length);j++)peak=Math.max(peak,values[j])
    if(!peak)continue
    const h=Math.max(2,height*Math.min(.98,.9*(peak/scale)**1.25))
    ctx.fillRect((i-shift)*step,(height-h)/2,Math.max(1,step*stride*.78),h)
  }
}
function lineTime(seconds){
  const tenths=Math.round(seconds*10)
  return timestamp(tenths/10)+'.'+tenths%10
}
setInterval(()=>{
  if(!document.body.classList.contains('booth')||!session||!$('needle'))return
  const t=session.mode==='idle'?0:Math.min(Math.max(0,screen.time),screen.duration)
  if(session.liveTrace)drawWave($('takeWave'),session.liveTrace,.24,'#56dfed')
  $('needle').style.left=(100*t/screen.duration)+'%'
  $('timer').textContent=lineTime(t)+' / '+lineTime(screen.duration)
},50)
document.addEventListener('keydown',e=>{
  if(view||!document.body.classList.contains('booth')||$('dialog').open||e.repeat||e.ctrlKey||e.altKey||e.metaKey)return
  if(e.code==='Space'||e.code==='KeyR'){
    e.preventDefault()
    if(e.code==='Space'&&session.mode==='preview')session.cancel()
    else $(e.code==='KeyR'?'recordLine':'hear')?.click()
  }
})


let view='',filter='all',clipScroll=0,feed=null,searchID=0,packBusy=false,loaded=false
const sources={all:'All sources',workshops:'Both Workshops',gamebanana:'GameBanana',choicervoicer:'Choicer Voicer',voicerpacks:'VoicerPacks',duboff:'Dub-Off','5099290':'Dub Night Live','5259730':'Dub Party'}
let filterKeys=['all','5099290','gamebanana','choicervoicer','voicerpacks','duboff']
const activePage=()=>['profile','discover'].includes(location.hash.slice(1))?location.hash.slice(1):''
function navigate(page){
  if(packBusy)return toast('Please wait while the pack is checked.')
  if(state&&page&&!['lobby','finished'].includes(state.phase))return toast('Return to the lobby to browse.')
  if(state?.phase==='finished'&&page==='discover')return toast('Start a new round to import clips.')
  history.pushState(null,'',location.pathname+location.search+(page?'#'+page:''))
  showPage(page)
}
function showPage(page){
  if(view==="discover"){clipScroll=window.scrollY;clipObserver?.disconnect()}
  if(state&&page&&!['lobby','finished'].includes(state.phase))page=''
  if($('dialog').open)close()
  $('profilePage').querySelectorAll('audio,video').forEach(m=>m.pause())
  if(session&&state?.phase==='lobby'&&session.mode!=='idle'){
    session.dispose()
    session=null
    studioKey=''
    screen.range()
  }
  view=page
  $('browse').classList.toggle('lobbyBrowse',!page&&state?.phase==='lobby')
  document.body.className=page?'hub':auth?'':'home'
  $('game').hidden=$('roombar').hidden=!!page||!auth
  $('welcome').hidden=!!page||!!auth
  $('returnGame').hidden=!page
  $('returnGame').textContent=auth?'Back to game':'Home'
  $('profilePage').hidden=page!=='profile'
  if(page!=='profile')$('profilePage').replaceChildren()
  $('discoverPage').hidden=page!=='discover'
  $('account').classList.toggle('cyan',page==='profile')
  $('browse').classList.toggle('cyan',page==='discover')
  document.title=(page==='profile'?'Profile · ':page?'Find clips · ':'')+gameName
  window.scrollTo(0,page==="discover"?clipScroll:0)
  updateTopButton()
  if(page==='profile'){
    $('profilePage').innerHTML='<div class="card">Loading profile…</div>'
    loadAccount().then(()=>{if(view==='profile')return account?library():signIn()}).catch(error)
  }else if(page==='discover'){
    renderDestination()
    openCatalog()
  }else if(state)render()
}
window.addEventListener('popstate',()=>showPage(activePage()))
bind('account',()=>navigate('profile'))
bind('browse',()=>navigate('discover'))
bind('returnGame',()=>navigate(''))

function historyRow(item,admin=false){
  const base=admin?'/admin-media/':'/library/'
  const video=item.kind==='video'
  const media=video?'video':'audio'
  const detail=video?item.credits.map(c=>esc(c.name)+' as '+esc(c.role)).join(' · '):esc(item.words)
  return `<article class="recordRow">
    <div class="recordInfo">
      <span class="typeTag ${video?'movieTag':''}">${video?'Group video':admin?'Kept take':'My take'}</span>
      ${admin?'<small>'+esc(item.owners)+'</small>':''}
      <h3>${esc(item.title)}</h3>
      <small>${libraryDate(item)} · ${timestamp(Math.ceil(item.duration))}</small>
      <p>${video?'':'<b>'+esc(item.role)+' · '+timestamp(item.start)+'</b> '}${detail}</p>
      <div class="pills">${libraryDownload(item,base)}${admin?'':button('remove'+item.id,'Remove','mini')}</div>
    </div>
    <${media} controls playsinline preload="none" src="${base}${item.id}"></${media}>
  </article>`
}

function adminDubs(){
  if(!account?.admin||view!=='profile')return
  $('profilePage').innerHTML=`
    <div class="pageTitle"><h1>Admin &middot; All dubs</h1>${button('myLibrary','My profile','mini')}</div>
    <section class="card stack historyPanel">
      <form class="pills" id="adminSearch">
        <input type="search" id="adminQuery" maxlength="160" placeholder="Title, account, role or line" aria-label="Search all dubs">
        <select id="adminKind" aria-label="Recording type"><option value="all">All recordings</option>
          <option value="video">Group videos</option><option value="take">Kept takes</option></select>
        ${button('searchDubs','Search','cyan')}
      </form>
      <div id="historyList"></div><div id="adminPages" class="pills"></div>
    </section>`
  const list=$('historyList')
  let generation=0,query='',kind='all'
  async function load(page){
    const key=++generation
    list.innerHTML='<p>Loading recordings...</p>'
    set('adminPages','')
    try{
      const {items,more}=await accountRequest('admin-library',{page,query,kind})
      if(!list.isConnected||key!==generation)return
      list.innerHTML=items.map(item=>historyRow(item,true)).join('')||'<p>No saved recordings found.</p>'
      set('adminPages',button('adminPrev','Previous','mini','',page===0)+'<span>Page '+(page+1)+'</span>'+
        button('adminNext','Next','mini','',!more))
      bind('adminPrev',()=>load(page-1))
      bind('adminNext',()=>load(page+1))
      window.scrollTo(0,0)
    }catch(e){
      if(list.isConnected&&key===generation)list.textContent=e.message
    }
  }
  bind('myLibrary',()=>showPage('profile'))
  $('adminSearch').onsubmit=e=>{
    e.preventDefault()
    query=$('adminQuery').value.trim()
    kind=$('adminKind').value
    load(0)
  }
  $('adminKind').onchange=()=>$('adminSearch').requestSubmit()
  return load(0)
}

async function library(mode='all'){
  const {items}=await accountRequest('library')
  if(view!=='profile')return
  const takes=items.filter(x=>x.kind==='take'),videos=items.filter(x=>x.kind==='video')
  const roles=new Set(takes.map(x=>x.round_id+'-'+x.role))
  const total=takes.reduce((sum,x)=>sum+x.duration,0)
  const stats=[['Group videos',videos.length],['Kept takes',takes.length],['Roles played',roles.size],['Recorded time',timestamp(Math.round(total))]]
  $('profilePage').innerHTML=`
    <div class="pageTitle"><h1>Your profile</h1>
      ${account.admin?button('adminDubs','Admin &middot; All dubs','cyan'):''}</div>
    <section class="card identity">
      <div class="row"><div class="person">${face(avatar)}<div><h2>${esc(account.name)}</h2><small>Stats from your saved history</small></div></div>
        ${auth?button('backLobby','Return to game','mini'):button('logout','Sign out','mini')}</div>
      <div class="stats">${stats.map(([name,num])=>'<div><strong>'+num+'</strong><span>'+name+'</span></div>').join('')}</div>
    </section>
    <section class="card stack historyPanel">
      <div class="row"><h2>Dub history</h2><input id="historyQuery" type="search" aria-label="Search history" placeholder="Search titles, roles or lines"></div>
      <div class="pills" id="historyFilters"></div>
      <div id="historyList"></div>
    </section>`
  const list=$('historyList')
  function display(){
    $('historyFilters').innerHTML=[['all','All history'],['video','Group videos'],['take','My takes']].map(([id,name])=>
      button('history'+id,name,'mini '+(mode===id?'cyan':''))).join('')
    for(const id of ['all','video','take'])bind('history'+id,()=>{mode=id;display()})
    const q=$('historyQuery').value.toLowerCase()
    const shown=items.filter(x=>(mode==='all'||x.kind===mode)&&
      [x.title,x.role,x.words,...x.credits.map(c=>c.name+' '+c.role)].join(' ').toLowerCase().includes(q))
    list.innerHTML=shown.map(item=>historyRow(item)).join('')||'<div class="status">'+(items.length?'No recordings match this filter.':'Your videos and kept takes will appear here after you play.')+'</div>'
    for(const item of shown)bind('remove'+item.id,()=>confirmAction('Remove from history?',item.kind==='video'?
      'This removes your copy. Other players keep theirs.':'This deletes your saved take. Completed videos stay unchanged.',async()=>{
        list.querySelectorAll('video,audio').forEach(m=>{m.pause();m.removeAttribute('src');m.load()})
        await accountRequest('remove',{item:item.id})
        await library(mode)
      }))
  }
  display()
  $('historyQuery').oninput=display
  if(account.admin)bind('adminDubs',adminDubs)
  bind('backLobby',()=>navigate(''))
  bind('logout',async()=>{
    await accountRequest('logout')
    showAccount(null)
    $('profilePage').replaceChildren()
    navigate('')
  })
}

function updatePick(pick,item){
  const added=item.source!=='gamebanana'&&state?.options?.some(x=>x.source===item.source&&x.id===item.id)
  pick.textContent=added?'Added':!auth?'Use pack':!votingOpen()?'Vote closed':item.source==='gamebanana'?'Choose file':'Add to vote'
  pick.disabled=!!added||!!auth&&!votingOpen()
}
function renderDestination(){
  $('guestIdentity').hidden=!!auth
  $('destination').textContent=!auth?'Pick a clip to start a new lobby.':votingOpen()?
    'Add clips to the vote in lobby '+auth.code+'. Everyone gets one vote.':
    'Voting is closed. The host can reopen it from the lobby.'
  $('returnGame').textContent=auth?(votingOpen()?'Back to vote':'Back to lobby'):'Home'
  $('localPack').disabled=$('localFolder').disabled=!!auth&&(!host()||!votingOpen())
  if(feed?.cards)for(const [key,card] of feed.cards){
    const item=feed.seen.get(key)||feed.local.get(key)
    if(item)updatePick(card.querySelector('button'),item)
  }
}
function sourceUrl(source,id){
  return source==='gamebanana'?'https://gamebanana.com/mods/'+id:'https://steamcommunity.com/sharedfiles/filedetails/?id='+id
}
function catalogApi(op,data){return api(op,data,null,'catalog')}
function parseLink(q){
  if(!/^https?:/.test(q))return null
  const url=new URL(q)
  if(url.hostname==='gamebanana.com'&&/^\/mods\/\d+/.test(url.pathname))
    return {source:'gamebanana',id:url.pathname.split('/')[2]}
  const scene=duboffLink(url)
  if(scene)return {source:'duboff',id:scene}
  const pack=voicerPacksLink(url)
  if(pack)return {source:'voicerpacks',id:pack}
  const slug=choicerLink(url)
  if(slug)return {source:'choicervoicer',id:slug}
  const id=workshopLink(url)
  if(id)return {source:'steam',id}
  throw Error('Paste a Dub-Off, Choicer Voicer, VoicerPacks, GameBanana or Steam Workshop link.')
}
let readClips=cachedPages(params=>catalogApi('search',params))
let catalogVisit=0
async function openCatalog(){
  const visit=++catalogVisit
  let workshops
  try{
    workshops=(await catalogApi('sources',{})).workshops
  }catch(e){
    if(view==='discover'&&visit===catalogVisit)$('catalogError').textContent=e.message
    return
  }
  if(view!=='discover'||visit!==catalogVisit)return
  const keys=['all',...(workshops.length>1?['workshops']:[]),...workshops,'gamebanana','choicervoicer','voicerpacks','duboff']
  if(keys.join()!==filterKeys.join()){
    filterKeys=keys
    if(!keys.includes(filter))filter='all'
    readClips=cachedPages(params=>catalogApi('search',params))
    loaded=false
  }
  if(!loaded)searchCatalog()
  else{sceneProgress();updateClipFooter();scheduleCounts()}
}
const clipObserver=window.IntersectionObserver?new IntersectionObserver(entries=>{
  if(entries.some(entry=>entry.isIntersecting)&&view==='discover'&&feed&&!countError&&(feed.visible<feed.filtered||!feed.error&&feed.emptyPages<2))
    loadClips()
},{rootMargin:'0px 0px 520px 0px'}):null

const rangeIds=['roleMin','roleMax','lineMin','lineMax']
let countOptions={},countError='',countActive=false
function applyCounts(){
  const options={sort:$('clipSort').value}
  countError=''
  for(const id of rangeIds){
    const input=$(id)
    if(!input.validity.valid)countError='Use whole numbers of zero or more.'
    if(input.value!=='')options[id]=input.valueAsNumber
  }
  for(const kind of ['role','line']){
    if(options[kind+'Min']>options[kind+'Max'])
      countError='Minimum '+kind+'s cannot exceed maximum '+kind+'s.'
  }
  countOptions=options
  countActive=!!options.sort||rangeIds.some(id=>options[id]!=null)
  if(feed){
    feed.limit=24
    feed.emptyPages=feed.noMatches=0
    includeLocalClips(feed)
    renderClips()
  }
}
for(const id of rangeIds)$(id).oninput=applyCounts
$('clipSort').onchange=applyCounts
bind('clearCounts',()=>{
  for(const id of [...rangeIds,'clipSort'])$(id).value=''
  applyCounts()
})
async function includeLocalClips(current){
  if(!countActive||countError||current.localBusy||current.localReady||
    !['all','duboff','voicerpacks'].includes(current.source))return
  current.localBusy=true
  try{
    const result=await readClips({source:current.source,query:current.query,localOnly:true})
    current.includeLocal(result.items)
    current.localReady=true
    current.localFailed=false
  }catch{current.localFailed=true}
  finally{
    current.localBusy=false
    if(current===feed&&countActive)renderClips()
  }
}

function updateClipFooter(){
  clipObserver?.disconnect()
  const footer=$('clipFooter')
  footer.hidden=!feed||!!countError
  const notice=$('countNotice')
  notice.classList.toggle('invalid',!!countError)
  notice.hidden=!feed||!(countActive||countError)
  if(!feed)return
  const {busy,error,query,continueWith,filtered:count,visible}=feed
  const more=feed.more&&!(countActive&&feed.source==='duboff'&&feed.localReady&&feed.local.size)
  const buffered=visible<count
  const localLoading=countActive&&feed.localBusy
  const message=feed.localFailed?'Local search unavailable. Showing loaded results.':
    localLoading?'Searching saved clips...':more?'Results update as more clips load.':''
  notice.textContent=countError||[message,countOptions.sort?'Unknown counts sort last.':'',
    rangeIds.some(id=>countOptions[id]!=null)?'Ranges include both ends and require known counts.':''].filter(Boolean).join(' ')
  $('results').setAttribute('aria-busy',String(!!(busy||localLoading)))
  $('clipCount').textContent=countError?'':(buffered?visible.toLocaleString()+' of ':'')+count.toLocaleString()+(count===1?' clip':' clips')
  $('found').textContent=countError?'Check your ranges':count?(query?'Search results':'Browse clips'):
    busy||localLoading?'Searching...':feed.pendingCounts?.size?'Checking counts...':error?'Search unavailable':
    more?'No matches yet':'No clips found'
  $('catalogError').textContent=error
  $('loadStatus').textContent=busy?(count?'Loading more clips...':'Searching...'):!more&&!buffered&&count?'End of results':''
  $('loadClips').hidden=busy||(!more&&!buffered)
  $('loadClips').textContent=error&&!buffered?'Try again':'Load more'
  $('continueClips').hidden=busy||!error||!continueWith?.length
  if(view==='discover'&&!footer.hidden&&!busy&&(buffered||more&&!localLoading&&!error&&feed.emptyPages<2))
    clipObserver?.observe(footer)
}
const countTargets=new Set()
let lookupTimer,readingCounts=false
const countObserver=window.IntersectionObserver?new IntersectionObserver(entries=>{
  for(const {target,isIntersecting} of entries){
    if(isIntersecting&&target.isConnected)countTargets.add(target)
    else countTargets.delete(target)
  }
  scheduleCounts()
}):null
function watchCounts(root){
  if(!countObserver)return
  for(const badge of root.querySelectorAll('[data-count-lookup]'))countObserver.observe(badge)
}
function scheduleCounts(delay=350){
  if(!readingCounts&&!lookupTimer&&(countTargets.size||feed?.pendingCounts?.size)&&view==='discover'&&!document.hidden)
    lookupTimer=setTimeout(updateCounts,delay)
}
document.addEventListener('visibilitychange',()=>scheduleCounts())
async function updateCounts(){
  lookupTimer=null
  if(readingCounts||document.hidden||view!=='discover')return
  for(const node of countTargets)if(!node.isConnected)countTargets.delete(node)
  const current=feed
  const keys=[...new Set([...Array.from(countTargets,node=>node.dataset.clip),...(feed?.pendingCounts||[])])].slice(0,24)
  if(!keys.length)return
  readingCounts=true
  let delay=2000
  try{
    const ready=await catalogApi('counts',{keys})
    if(current!==feed)return
    let changed=false
    for(const [key,counts] of Object.entries(ready)){
      if(feed?.seen.has(key)){
        setCounts(key,counts)
        changed=true
      }
    }
    for(const node of countTargets){
      const key=node.dataset.clip
      if(!Object.hasOwn(ready,key))continue
      countTargets.delete(node)
      countObserver?.unobserve(node)
      node.removeAttribute('data-count-lookup')
      if(ready[key].lineCount&&node.isConnected)node.outerHTML=clipStats(ready[key],key)
    }
    if(changed)renderClips()
  }catch{delay=15000}
  finally{readingCounts=false;scheduleCounts(delay)}
}
function clipStats(item={},key=''){
  if(!key&&item.source&&item.id)key=item.source+'/'+item.id
  const lookup=!item.lookupDone&&(key.startsWith('gamebanana/')||key.startsWith('choicervoicer/'))&&
    (item.lineCount==null||item.roleCount==null)
  applyKnownCounts(item)
  const badge=(kind,symbol)=>{
    const title=item[kind+'Count']==null?' title="Count unavailable in this clip&#39;s metadata"':''
    return '<span'+title+'>'+icon(symbol)+countLabel(item,kind)+'</span>'
  }
  return '<span class="clipStats" '+(lookup?'data-count-lookup ':'')+'data-clip="'+esc(key)+'">'+badge('role','users')+badge('line','lines')+
    (item.perClip?'<em>per clip</em>':'')+'</span>'
}
function sourceLink(item){
  return '<a class="btn mini" href="'+esc(item.url)+'" target="_blank" rel="noopener noreferrer">Source</a>'
}
function lookupNeeded(item){
  return ['choicervoicer','gamebanana'].includes(item.source)&&
    (item.roleCount==null||item.lineCount==null)
}
function applyKnownCounts(item){
  if((item.source==='5099290'||item.source==='5259730')&&item.lineCount==null){
    try{
      const local=JSON.parse(localStorage.getItem('clipCounts/'+item.id))
      if(Number.isInteger(local?.roleCount)&&Number.isInteger(local.lineCount)){
        item.roleCount=local.roleCount
        item.lineCount=local.lineCount
      }
    }catch{}
  }
}
function setCounts(key,counts){
  if(!feed)return
  const item=feed.seen.get(key)||feed.local.get(key)
  if(!item)return
  item.lookupDone=true
  if(counts.lineCount!=null){
    Object.assign(item,counts)
    feed.cards.delete(key)
  }
}
function clipCard(item,key){
  const card=document.createElement('article')
  card.className='card resultCard'
  card.innerHTML='<div class="thumbnail">'+(item.preview?'<img loading="lazy" decoding="async" referrerpolicy="no-referrer" src="'+esc(item.preview)+'" alt="">':icon('movie'))+'</div>'+
    '<span class="typeTag from'+item.source+'">'+sources[item.source]+'</span>'+
    '<h3>'+esc(item.title)+'</h3>'+clipStats(item,key)+'<small>'+esc(item.detail)+'</small>'+
    '<div class="pills">'+sourceLink(item)+'<button class="mini yellow">Use pack</button></div>'
  const pick=card.querySelector('button')
  updatePick(pick,item)
  pick.onclick=()=>Promise.resolve().then(()=>usePack(item)).catch(error)
  return card
}
function renderClips(){
  if(!feed)return
  const list=feed.items(countActive)
  const matches=countError?[]:selectClips(list,countOptions)
  feed.filtered=matches.length
  const shown=countActive?matches.slice(0,feed.limit):matches
  feed.visible=shown.length
  const root=$('results')
  const cards=shown.map(item=>{
    const key=item.source+'/'+item.id
    if(!feed.cards.has(key))feed.cards.set(key,clipCard(item,key))
    return feed.cards.get(key)
  })
  // Keep existing cards when pages arrive so thumbnails and focus survive.
  const keep=new Set(cards)
  for(const card of [...root.children]){
    if(keep.has(card))continue
    const badge=card.querySelector('[data-count-lookup]')
    if(badge){countTargets.delete(badge);countObserver?.unobserve(badge)}
    card.remove()
  }
  cards.forEach((card,i)=>{
    if(root.children[i]!==card)root.insertBefore(card,root.children[i]||null)
  })
  watchCounts(root)
  // Filtering can hide a card before the visibility observer gets its counts.
  // Only resolve missing fields used by the filter, on already loaded pages.
  feed.pendingCounts=new Set()
  if(!countError&&countActive){
    for(const [key,item] of feed.seen){
      if(item.lookupDone||!lookupNeeded(item))continue
      const missing=rangeIds.some(id=>countOptions[id]!=null&&item[id.slice(0,4)+'Count']==null)
      if(missing)feed.pendingCounts.add(key)
    }
  }
  scheduleCounts()
  updateClipFooter()
}
async function loadClips(){
  const current=feed
  if(!current||current.busy||packBusy)return
  if(current.visible<current.filtered){
    current.limit+=24
    renderClips()
    return
  }
  if(!current.more)return
  const before=current.filtered
  const pending=current.next(readClips)
  updateClipFooter()
  const items=await pending
  if(current!==feed)return
  for(const item of items){
    const key=item.source+'/'+item.id
    const row=current.seen.get(key)
    applyKnownCounts(row)
    if(current.local.has(key))current.cards.delete(key)
  }
  renderClips()
  if(countActive&&current.filtered===before&&!current.error){
    current.noMatches=(current.noMatches||0)+1
    if(current.noMatches>=2)current.emptyPages=2
    updateClipFooter()
  }else current.noMatches=0
}
bind('loadClips',loadClips)
bind('continueClips',()=>{
  if(!feed?.continueWith?.length||feed.busy||packBusy)return
  feed.advance(feed.continueWith)
  return loadClips()
})
function updateTopButton(){
  $('topClips').hidden=view!=='discover'||window.scrollY<260
}
window.addEventListener('scroll',updateTopButton,{passive:true})
bind('topClips',()=>{
  window.scrollTo(0,0)
  $('query').focus({preventScroll:true})
})
let sceneTimer
async function sceneProgress(){
  clearTimeout(sceneTimer)
  const label=$('sceneStatus')
  label.hidden=filter!=='duboff'
  if(label.hidden||view!=='discover')return
  try{
    const {cached,total}=await catalogApi('scene-status',{})
    if(filter!=='duboff'||view!=='discover')return
    label.textContent=cached+' of '+total+' scenes saved locally.'+(cached<total?' You can use any scene while downloads continue.':'')
    if(cached<total)sceneTimer=setTimeout(sceneProgress,15000)
  }catch{label.hidden=true}
}
async function searchCatalog(){
  if(packBusy)return
  const query=$('query').value.trim()
  const n=++searchID
  sceneProgress()
  loaded=true
  feed=null
  updateClipFooter()
  $('packPanel').hidden=true
  $('filters').innerHTML=filterKeys.map(k=>
    button('filter'+k,sources[k],'mini '+(filter===k?'cyan':''))).join('')
  for(const k of filterKeys)bind('filter'+k,()=>{if(!packBusy){filter=k;searchCatalog()}})
  $('catalogError').textContent=''
  $('clipCount').textContent=''
  $('found').textContent='Searching...'
  countObserver?.disconnect()
  countTargets.clear()
  $('results').replaceChildren()
  $('results').setAttribute('aria-busy','false')
  try{
    const link=parseLink(query)
    if(link){
      const info=await catalogApi('info',link)
      if(n!==searchID)return
      $('found').textContent='Linked pack'
      const item={...link,source:info.source||link.source,title:info.title}
      if(item.source==='gamebanana')await packDetails(item,info)
      else{
        panel(`<div class="row"><h2>${esc(item.title)}</h2>${clipStats(info)}${['choicervoicer','voicerpacks'].includes(item.source)?sourceLink(info):''}${button('pickLinked','Use pack','yellow')}</div>`)
        updatePick($('pickLinked'),item)
        bind('pickLinked',()=>usePack(item,info))
      }
      return
    }
    feed=new ClipFeed(filter,query)
    feed.cards=new Map()
    includeLocalClips(feed)
    await loadClips()
  }catch(e){
    if(n!==searchID)return
    $('found').textContent='Search unavailable'
    $('catalogError').textContent=e.message
  }
}
$('searchForm').onsubmit=e=>{e.preventDefault();searchCatalog()}
function panel(html){
  const el=$('packPanel')
  el.hidden=false
  el.innerHTML=html
  watchCounts(el)
  el.scrollIntoView({block:'nearest'})
}
function packError(e){
  panel('<h3>Couldn’t import this pack</h3><p id="packError"></p>'+button('hidePanel','Close','mini'))
  $('packError').textContent=e.message
  bind('hidePanel',()=>{$('packPanel').hidden=true})
}
function steamPanel(item){
  return `<section class="workshopMethod">
    <p>Download the full ZIP from ManifestDeX, then upload it here without unzipping it.</p>
    <div class="pills">
      <a class="btn mini" href="${manifestDexUrl(item.id)}" target="_blank" rel="noopener noreferrer">1. Open ManifestDeX</a>
      ${button('pickZip','2. Upload ZIP','mini yellow')}
      <input type="file" id="workshopZip" accept=".zip,application/zip" hidden>
    </div>
  </section>`
}
function usePack(item,info){
  if(item.source==='gamebanana')return packDetails(item,info)
  return suggestClip(item)
}
async function suggestClip({source,id},file){
  if(packBusy)return
  packBusy=true
  try{
    await ensureLobby()
    await api('suggest',{source,id,file})
    $('packPanel').hidden=true
    packBusy=false
    navigate('')
  }catch(e){packError(e)}
  finally{packBusy=false}
}
async function packDetails(item,info){
  if(packBusy)return
  packBusy=true
  panel('<p>Checking available files&hellip;</p>')
  try{
    info ||= await catalogApi('info',{id:item.id,source:item.source})
    panel('<div class="row"><h2>'+esc(info.title)+'</h2>'+button('hidePanel','Close','mini')+'</div>'+
      '<p>Each file is a separate pack. Choose one to add to the vote.</p>'+
      '<div class="pills"><a class="btn mini" href="'+sourceUrl(item.source,item.id)+'" target="_blank" rel="noreferrer">Open GameBanana</a></div>'+
      info.files.map((file,i)=>'<div class="row fileOption"><div><strong>'+esc(file.name)+'</strong>'+
        clipStats(file,item.source+'/'+item.id+'/'+file.id)+'<small>'+(Math.floor(file.size/100000)/10).toFixed(1)+' MB</small></div>'+
        button('version'+i,'Add to vote','yellow','',!!auth&&!votingOpen())+'</div>').join(''))
    bind('hidePanel',()=>{$('packPanel').hidden=true})
    info.files.forEach((f,i)=>bind('version'+i,()=>suggestClip(item,f.id)))
  }catch(e){packError(e)}
  finally{packBusy=false}
}
async function ensureLobby(){
  if(auth){
    if(!votingOpen())throw Error('Voting is closed. Return to the lobby.')
    return
  }
  const name=await names.forLobby()
  auth=await api('create',{name,avatar},null,null)
  sessionStorage.room=JSON.stringify(auth)
  await poll()
}
async function importPack(data,blob){
  if(packBusy)return
  packBusy=true
  panel('<h3 role="status">Checking pack&hellip;</h3>')
  try{
    await ensureLobby()
    const result=await api('pack',data,blob)
    if(result.counts?.lineCount&&(result.catalogKey||result.workshopId)){
      if(result.workshopId){
        try{localStorage.setItem('clipCounts/'+result.workshopId,JSON.stringify(result.counts))}catch{}
      }
      if(feed){
        if(result.catalogKey)setCounts(result.catalogKey,result.counts)
        if(result.workshopId)for(const source of ['5099290','5259730'])
          setCounts(source+'/'+result.workshopId,result.counts)
        renderClips()
      }
      readClips=cachedPages(params=>catalogApi('search',params))
    }
    if(result.choices){
      panel('<h2>Choose a clip</h2><div class="clipChoices">'+result.choices.map((name,i)=>button('option'+i,'<span>'+esc(name)+'</span>'+clipStats(result.choiceCounts?.[i]))).join('')+'</div>'+button('cancelPack','Cancel','mini'))
      result.choices.forEach((name,i)=>bind('option'+i,()=>importPack({stage:result.stage,choice:i})))
      bind('cancelPack',async()=>{await api('pack',{stage:result.stage,cancel:true});$('packPanel').hidden=true})
    }else{
      await api('state')
      $('packPanel').hidden=true
      packBusy=false
      navigate('')
      toast(state.roles.length?'Pack added to the vote.':'This pack has no dialogue. Choose a different pack.')
    }
  }catch(e){
    packError(e)
  }finally{packBusy=false}
}
for(const [open,id] of [['localPack','archiveInput'],['localFolder','folderInput']]){
  bind(open,()=>$(id).click())
  $(id).onchange=()=>{
    const files=[...$(id).files]
    $(id).value=''
    if(!files.length)return
    if(files.length>4096||files.reduce((a,f)=>a+f.size,0)>1024**3)return packError(Error('Choose a pack under 1 GiB with up to 4,096 files.'))
    const folder=id==='folderInput'
    const name=(folder?files[0].webkitRelativePath.split('/')[0]:files[0].name.replace(/\.[^.]+$/,'')).slice(0,24)
    let blob=files[0]
    if(folder){
      const manifest=new TextEncoder().encode(JSON.stringify(files.map(f=>[f.webkitRelativePath,f.size])))
      const head=new DataView(new ArrayBuffer(4))
      head.setUint32(0,manifest.length)
      blob=new Blob([head,manifest,...files])
    }
    importPack({name,folder},blob)
  }
}
async function start(){
  if(sessionStorage.roomNotice){
    toast(sessionStorage.roomNotice)
    sessionStorage.removeItem('roomNotice')
  }
  await loadAccount().catch(e=>{showAccount(null);error(e)})
  if(auth)await poll()
  showPage(activePage())
}
start()
