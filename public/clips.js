// Build navigation targets from provider identifiers, including for cached cards.
export function sourceUrl(source,id){
  if(typeof id!=='string')return ''
  if(source==='duboff'&&/^[a-zA-Z0-9][a-zA-Z0-9_-]{0,139}$/.test(id))
    return 'https://app.dub-off.com/solo/'+id
  if(source==='choicervoicer'&&/^[a-z0-9][a-z0-9-]{0,119}$/.test(id))
    return 'https://choicervoicer.com/packs/'+id+'/'
  if(source==='voicerpacks'&&/^[a-z0-9][a-z0-9-]{0,159}$/.test(id))
    return 'https://voicerpacks.com/packs/'+id
  if(!/^[0-9]{1,15}$/.test(id))return ''
  if(source==='gamebanana')return 'https://gamebanana.com/mods/'+id
  if(source==='5099290'||source==='5259730')return 'https://steamcommunity.com/sharedfiles/filedetails/?id='+id
  return ''
}

export function countLabel(item,kind){
  const count=item[kind+'Count'],max=item[kind+'CountMax']
  if(!Number.isInteger(count)||count<0)return (kind==='role'?'Roles':'Lines')+' &mdash;'
  const range=Number.isInteger(max)&&max>count
  return count+(range?'&ndash;'+max:'')+' '+kind+(count===1&&!range?'':'s')
}


// Match a single scene against both ranges. Old cached packs may have
// only min/max totals, in which case the displayed range is all we know.
export function countMatches(item,options){
  function accepts(value,max,lo,hi){
    if(lo==null&&hi==null)return true
    return Number.isInteger(value)&&value>=0&&(lo==null||(max??value)>=lo)&&(hi==null||value<=hi)
  }
  const {roleMin,roleMax,lineMin,lineMax}=options
  if(item.countPairs?.length)return item.countPairs.some(([roles,lines])=>
    accepts(roles,roles,roleMin,roleMax)&&accepts(lines,lines,lineMin,lineMax))
  return accepts(item.roleCount,item.roleCountMax,roleMin,roleMax)&&
    accepts(item.lineCount,item.lineCountMax,lineMin,lineMax)
}

export function selectClips(items,options){
  const result=items.filter(item=>countMatches(item,options))
  if(!options.sort)return result
  const field=options.sort.startsWith('role')?'roleCount':'lineCount'
  const desc=options.sort.endsWith('Desc')
  const value=item=>desc?item[field+'Max']??item[field]:item[field]
  return result.sort((a,b)=>{
    const x=value(a),y=value(b)
    if(!Number.isInteger(x))return Number.isInteger(y)?1:0
    if(!Number.isInteger(y))return -1
    return desc?y-x:x-y
  })
}

export function duboffLink(url){
  if(url.hostname!=='app.dub-off.com'||url.port||url.username||url.password)return
  return url.pathname.match(/^\/solo\/(?:scenes\/)?(?!scenes(?:\/|$))([a-zA-Z0-9][a-zA-Z0-9_-]{0,139})(?:\/cast)?\/?$/)?.[1]
}

export function voicerPacksLink(url){
  if(url.hostname!=='voicerpacks.com'||url.port||url.username||url.password)return
  return url.pathname.match(/^\/packs\/([a-z0-9][a-z0-9-]{0,159})\/?$/)?.[1]
}

export function choicerLink(url){
  if(url.hostname!=='choicervoicer.com'||url.port||url.username||url.password)return
  return url.pathname.match(/^\/packs\/([a-z0-9][a-z0-9-]{0,119})\/?$/)?.[1]
}

// Public listing pages only. Pack details, downloads and player data never enter this cache.
export function cachedPages(request,now=Date.now){
  const pages=new Map()
  return params=>{
    const key=JSON.stringify(params)
    const hit=pages.get(key)
    pages.delete(key)
    if(hit && hit.expires>now()){
      pages.set(key,hit)
      return hit.response
    }
    const entry={expires:now()+120000}
    const discard=()=>{if(pages.get(key)===entry)pages.delete(key)}
    entry.response=request(params).then(data=>{
      if(Object.keys(data.errors).length)discard()
      return data
    },err=>{discard();throw err})
    pages.set(key,entry)
    if(pages.size>32)pages.delete(pages.keys().next().value)
    return entry.response
  }
}

export class ClipFeed{
  constructor(source,query){
    this.source=source
    this.query=query
    this.seen=new Map()
    this.local=new Map()
    this.limit=24
    this.filtered=0
    this.visible=0
    this.page=1
    this.more=true
    this.busy=false
    this.error=''
    this.emptyPages=0
  }
  items(includeLocal){
    const items=[...this.seen.values()]
    if(includeLocal)for(const [key,item] of this.local)if(!this.seen.has(key))items.push(item)
    return items
  }
  includeLocal(items){
    for(const item of items)this.local.set(item.source+'/'+item.id,{...item})
  }
  async next(read){
    if(this.busy||!this.more)return
    this.busy=true
    this.error=''
    try{
      const {source,query,page,remaining}=this
      const data=await read({source,query,page,remaining})
      const fresh=data.items.filter(item=>{
        const key=item.source+'/'+item.id
        if(this.seen.has(key))return false
        this.seen.set(key,{...item})
        return true
      })
      this.emptyPages=fresh.length?0:this.emptyPages+1
      this.error=Object.values(data.errors).join(' ')
      if(this.error){
        // Retry this page without duplicating results. Other sources may continue.
        this.continueWith=data.nextSources
      }else{
        this.advance(data.nextSources)
      }
      return fresh
    }catch(e){
      this.error=e.message||'Could not load clips.'
      return []
    }finally{
      this.busy=false
    }
  }
  advance(remaining){
    this.remaining=remaining
    this.more=remaining.length>0
    this.page++
    this.continueWith=null
    this.error=''
  }
}
