const adjectives='Sunny Brave Cosmic Jazzy Happy Swift Chill Tiny Bouncy Loud Fancy Clever Lucky Mighty Velvet Wild Witty Nova Bold Silly Royal Frosty Snappy Neon Funky Turbo Daring Dreamy Goofy Peachy Merry Zesty'.split(' ')
const animals='Otter Fox Panda Gecko Tiger Yak Frog Shark Finch Falcon Badger Goose Parrot Koala Ferret Owl Moose Lynx Toucan Llama Turtle Husky Eagle Raven Seal Bunny Bear Duck Squid Moth Cat Wombat'.split(' ')
const pick=list=>list[Math.floor(Math.random()*list.length)]
export function randomName(previous=''){
  const pair=pick(adjectives)+' '+pick(animals)
  return pair===previous?pair+' '+(Math.floor(Math.random()*90)+10):pair
}

const guestKey='guestDisplayName'
const normalize=name=>name.trim().replace(/\s+/g,' ')

// One preference for both inputs. Only guest names belong in browser storage.
export function setupNames(home,pack,request,onError){
  const fields=[home,pack]
  let profile,timer
  const display=value=>{for(const field of fields)field.value=value}
  function save(initial=false){
    clearTimeout(timer)
    const current=profile
    const name=normalize(home.value)
    if(!name||!current||current.saved===name)return current?.pending
    if(current.id==null){
      try{localStorage.setItem(guestKey,name);current.saved=name}
      catch{onError(Error('This browser could not remember your guest name.'))}
      return
    }
    if(current.pending)return current.pending
    current.pending=request({accountId:current.id,name,initial}).then(result=>{
      current.saved=result.displayName
      if(profile===current&&normalize(home.value)===name)display(result.displayName)
    }).catch(onError).finally(()=>{
      current.pending=null
      if(profile===current&&normalize(home.value)!==name)return save()
    })
    return current.pending
  }
  function restore(user,saved){
    clearTimeout(timer)
    if(!user){
      try{saved=localStorage.getItem(guestKey)}catch{}
    }
    if(!saved?.trim()||saved.length>24)saved=null
    profile={id:user?.id,saved}
    display(saved||randomName())
    for(const field of fields)field.disabled=false
    if(!saved)return save(true)
  }
  for(const field of fields){
    field.oninput=()=>{
      for(const other of fields)if(field!==other)other.value=field.value
      clearTimeout(timer)
      if(profile?.id==null)save()
      else timer=setTimeout(save,450)
    }
    field.onchange=()=>save()
  }
  function shuffle(){
    display(randomName(home.value))
    return save()
  }
  async function forLobby(){
    display(normalize(home.value)||profile?.saved||randomName())
    await save()
    return home.value
  }
  globalThis.addEventListener('pagehide',()=>save())
  return {restore,shuffle,save,forLobby}
}
