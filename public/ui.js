import {icon} from './art.js'
let timer,modalCleanup
const $=id=>document.getElementById(id)
const esc=s=>String(s).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')
function toast(msg){
  clearTimeout(timer)
  const node=$('dialog').open?$('alert'):$('toast')
  node.textContent=msg
  node.hidden=false
  timer=setTimeout(()=>node.hidden=true,4600)
}
function error(e){if(e.message!=='Cancelled')toast(e.message||'Something went wrong. Please try again.')}
function bind(id,fn){
  if($(id))$(id).onclick=e=>Promise.resolve().then(()=>fn(e)).catch(error)
}
function set(id,html){
  const el=$(id)
  if(el && el.dataset.last!==html){el.innerHTML=html;el.dataset.last=html}
}
function button(id,title,style='',symbol='',disabled=false){
  return '<button id="'+id+'" class="'+style+'" '+(disabled?'disabled':'')+'>'+(symbol?icon(symbol):'')+title+'</button>'
}
function modal(title,html,cleanup){
  if($('dialog').open)close()
  modalCleanup=cleanup
  $('dialog').innerHTML='<div class="row"><h2>'+title+'</h2><button class="icon" aria-label="Close" id="dismiss">'+icon('close')+'</button></div><div class="stack">'+html+'<p role="alert" class="status rec" hidden id="alert"></p></div>'
  bind('dismiss',close)
  $('dialog').showModal()
}
function close(){
  $('dialog').querySelectorAll('video,audio').forEach(media=>{media.pause();media.removeAttribute('src');media.load()})
  $('dialog').close()
  modalCleanup?.()
  modalCleanup=null
  $('dialog').replaceChildren()
}
$('dialog').oncancel=e=>{e.preventDefault();close()}
$('dialog').onclick=e=>{if(e.target===$('dialog')){
  const r=e.target.getBoundingClientRect()
  if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)close()
}}
function confirmAction(title,text,fn){
  modal(title,'<p>'+text+'</p>'+button('confirm','Confirm','yellow'))
  bind('confirm',()=>{close();return fn()})
}
function timestamp(t){
  return Math.floor(t/60)+':'+String(Math.floor(t%60)).padStart(2,'0')
}

export {$,esc,toast,error,bind,set,button,modal,close,confirmAction,timestamp}
