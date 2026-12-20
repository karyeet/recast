// Parse the ID only. The server resolves the game and validates the item with Steam.
export function workshopLink(url){
  if(url.hostname==='manifestdex.com'||url.hostname==='www.manifestdex.com'){
    return url.pathname.match(/^\/(?:[a-z]{2}(?:-[a-z]{2})?\/)?workshop\/downloader\/([0-9]{1,15})\/?$/i)?.[1]
  }
  if(url.hostname==='ggntw.com'||url.hostname==='www.ggntw.com'){
    return url.pathname.match(/^\/steam\/([0-9]{1,15})\/?$/)?.[1]
  }
  if(url.hostname==='steamcommunity.com'){
    const id=url.searchParams.get('id')
    if(/^\d{1,15}$/.test(id))return id
  }
}



export function manifestDexUrl(id){
  if(!/^[0-9]{1,15}$/.test(id))throw Error('Invalid Workshop item ID.')
  return 'https://manifestdex.com/workshop/downloader/'+id
}
