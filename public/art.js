const paths={
 lines:'M4 3h16v18H4zM8 8h8M8 12h8M8 16h5',
 search:'M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 0 1 15 0ZM16 16l6 6',
 account:'M16 7a4 4 0 1 1-8 0 4 4 0 1 1 8 0M4 21v-2a5 5 0 0 1 5-5h6a5 5 0 0 1 5 5v2',
 download:'M12 3v12m-5-5 5 5 5-5M4 16v5h16v-5',
 edit:'M4 20l1-5L17 3l4 4L9 19ZM14 6l4 4',
 plus:'M12 4v16M4 12h16',
 users:'M14 20v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2M12 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0M17 4a4 4 0 0 1 0 7.5M18 14a5 5 0 0 1 4 5v1',
 help:'M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0M9 9a3 3 0 1 1 5 2.2c-1 .8-2 1-2 2.4M12 17h.01',
 mic:'M9 5a3 3 0 1 1 6 0v7a3 3 0 0 1-6 0ZM5 11v1a7 7 0 0 0 14 0v-1M12 19v3M9 22h6',
 dice:'M6 3H18Q21 3 21 6V18Q21 21 18 21H6Q3 21 3 18V6Q3 3 6 3M8 8h.1M16 8h.1M12 12h.1M8 16h.1M16 16h.1',
 sound:'M3 9H7L12 5V19L7 15H3ZM16 9q3 3 0 6M19 5q7 7 0 14',
 mute:'M3 9H7L12 5V19L7 15H3ZM16 10l5 5M16 15l5-5',
 close:'M6 6l12 12M18 6 6 18',
 copy:'M8 8H21V21H8ZM4 15H3V3H15V4',
 movie:'M3 10h18v11H3ZM3 10l-1-5 18-3 1 5ZM7 5l3 4M13 4l3 4M15 15.5l-5-2.5v5Z',
 play:'M6 3v18l14-9Z',
 stop:'M5 5h14v14H5z',
 check:'M3 12l6 6L21 5',
 upload:'M3 16v5h18v-5M12 16V3M6 9l6-6 6 6',
 youtube:'M10 8l6 4-6 4ZM6 4h12q4 0 4 4v8q0 4-4 4H6q-4 0-4-4V8q0-4 4-4'
}
export function icon(key) {
 return '<svg class="ico" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linejoin="round" stroke-linecap="round"><path d="'+paths[key]+'"/></svg>'
}
export function face(n){
 const c=['#b77bff','#51eeae','#ff97b3','#51d5ff','#ffb741','#ffa0f6','#bae33b','#ff7567'][n]
 const smile=['M17 33Q32 55 47 33Z','M18 35Q32 45 46 35','M21 36Q32 25 43 36Z','M18 33Q25 56 45 33Z'][n%4]
 const eyes=n%3===1?'<circle cx="32" cy="25" r="11" fill="white"/><circle cx="34" cy="26" r="5"/>':
 '<ellipse cx="23" cy="25" rx="7" ry="9" fill="white"/><ellipse cx="41" cy="24" rx="7" ry="9" fill="white"/><circle cx="25" cy="26" r="3"/><circle cx="42" cy="25" r="3"/>'
 return '<svg viewBox="0 0 64 64" class="face" aria-hidden="true" stroke="#170e2b" stroke-width="2.6" fill="#170e2b" stroke-linejoin="round"><circle cx="32" cy="33" r="28" stroke-width="3.2" fill="'+c+'"/><path fill="#fff076" d="M10 18Q6 11 10 3L22 10ZM44 10L54 3Q59 13 54 18Z"/>'+eyes+'<path d="'+smile+'"/><path fill="white" stroke="none" d="M25 34h7l-3 6Z"/><path d="M9 31l4-2m38 0 4 2"/></svg>'
}
