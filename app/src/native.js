// Runs before the page when it is shown by the application. It gives the page `organNative`, for the sampled organs, and MIDI
// through the application, with the same functions as the Web MIDI API, so that the page needs no permission from a browser.
(()=>{
 'use strict';
 const PORT=__PORT__,TOKEN='__TOKEN__',RATE=__RATE__;
 if(window.top!==window)return;
 const at=what=>'127.0.0.1:'+PORT+'/'+what+'/'+TOKEN;
 // A connection that keeps messages until it is open.
 function connect(what,receive){
  let waiting=[],socket=new WebSocket('ws://'+at(what));socket.binaryType='arraybuffer';
  socket.onopen=()=>{for(let m of waiting)socket.send(m);waiting=null;};
  if(receive)socket.onmessage=e=>receive(e.data);
  return {send:m=>{if(waiting)waiting.push(m);else if(socket.readyState===1)socket.send(m);}};
 }
 const stored=[],play=connect('play'),bulk=connect('bulk',text=>{let {resolve,reject}=stored.shift();if(text==='ok')resolve();else reject(Error('The recording could not be stored.'));});
 const tell=m=>play.send(JSON.stringify(m));

 // MIDI
 let ports=null,ready,first=new Promise(r=>ready=r);
 const accesses=new Set();
 class Port extends EventTarget{
  #heard=null;
  constructor(type,{id,name,error}){super();Object.assign(this,{type,id,name,manufacturer:'',version:'',state:'connected',connection:'closed',error,onstatechange:null});}
  get onmidimessage(){return this.#heard;}
  set onmidimessage(f){this.#heard=typeof f==='function'?f:null;if(this.#heard)this.connection='open';}
  async open(){if(this.error)throw new DOMException(this.error,'InvalidAccessError');this.connection='open';return this;}
  async close(){this.connection='closed';return this;}
  receive(data){if(this.connection!=='open')return;let e=new Event('midimessage');e.data=Uint8Array.from(data);this.#heard?.call(this,e);this.dispatchEvent(e);}
 }
 class Output extends Port{
  constructor(port,sysex){super('output',port);this.sysex=sysex;}
  send(data,time){
   data=Array.from(data);
   if(!data.length||data[0]<128||data.some(b=>!Number.isInteger(b)||b<0||b>255))throw new TypeError('Not a MIDI message.');
   if(data[0]===240&&!this.sysex)throw new DOMException('System exclusive messages are not enabled.','InvalidAccessError');
   if(this.state!=='connected')throw new DOMException('This output is not connected.','InvalidStateError');
   this.connection='open';
   let wait=time?time-performance.now():0,go=()=>tell({type:'midi',port:this.id,data});
   if(wait>1)setTimeout(go,wait);else go();
  }
  clear(){}
 }
 class Access extends EventTarget{
  constructor(sysex){super();this.sysexEnabled=sysex;this.inputs=new Map();this.outputs=new Map();this.onstatechange=null;this.update();}
  update(){
   let changed=[];
   for(let [map,list,make] of [[this.inputs,ports.inputs,p=>new Port('input',p)],[this.outputs,ports.outputs,p=>new Output(p,this.sysexEnabled)]]){
    for(let p of list)if(!map.has(p.id)){let port=make(p);map.set(p.id,port);changed.push(port);}else map.get(p.id).error=p.error;
    for(let [id,port] of map)if(!list.some(p=>p.id===id)){port.state='disconnected';port.connection='closed';map.delete(id);changed.push(port);}
   }
   return changed;
  }
 }
 Object.defineProperty(navigator,'requestMIDIAccess',{configurable:true,value:async options=>{await first;let a=new Access(!!options?.sysex);accesses.add(a);return a;}});

 // A JSON text with lists of numbers after it, for the long messages.
 function pack(head,...lists){
  let text=new TextEncoder().encode(JSON.stringify(head)),at=4+Math.ceil(text.length/4)*4;
  let all=new Uint8Array(at+lists.reduce((n,d)=>n+d.byteLength,0)).fill(32,4,at);
  new DataView(all.buffer).setUint32(0,at-4,true);all.set(text,4);
  for(let d of lists){all.set(new Uint8Array(d.buffer,d.byteOffset,d.byteLength),at);at+=d.byteLength;}
  return all;
 }
 const native={
  rate:RATE,status:null,
  // Takes the messages of the player of the Eminent voices, for one division.
  tone(out,m){
   if(m.type==='table')play.send(pack({type:'table',table:m.table},m.a,m.b));
   else if(m.type==='forget')tell({type:'forgetTable',table:m.table});
   else if(m.type==='on')tell({...m,type:'tone',out});
   else tell({type:'toneOff',id:m.id,hard:m.type==='kill'});
  },
  // Takes the messages of the player of the Aeolus voices.
  pipes(m){
   if(m.type==='plan'){
    let lists=[],size=a=>{lists.push(Float32Array.from(a));return a.length;};
    let ranks=m.plan.ranks.map(r=>({...r,wave:size(r.wave),base:size(r.base),wander:r.wander.map(size),layers:r.layers.map(l=>({curve:size(l.curve),wave:size(l.wave)}))}));
    play.send(pack({type:'plan',key:m.key,ranks},...lists));
   }
   else if(m.type==='on')tell({type:'pipes',notes:m.notes});
   else if(m.type==='off')tell({type:'pipesOff',ids:m.ids});
   else if(m.type==='forget')tell({type:'forgetPlans',key:m.key});
   else if(m.type==='clear')tell({type:'pipesSilence'});
   else if(m.type==='tremulant')tell(m);
  },
  echo(buffer){play.send(pack({type:'echo'},buffer.getChannelData(0),buffer.getChannelData(1)));},
  // Takes the messages of the sample player. The promise for a recording is kept once it can be played.
  post(m){
   if(m.type==='sound'){
    let {data,steps,...rest}=m.sound,all=pack({...rest,key:m.key,steps:steps.length},steps,data);
    return new Promise((resolve,reject)=>{stored.push({resolve,reject});bulk.send(all);});
   }
   if(m.type==='clear'||m.type==='forget')bulk.send(JSON.stringify(m));else tell(m);
   return Promise.resolve();
  }
 };
 connect('events',text=>{
  let m=JSON.parse(text);
  if(m.type==='midi'){for(let a of accesses)a.inputs.get(m.port)?.receive(m.data);}
  else if(m.type==='status')native.status=m;
  else if(m.type==='sendError')console.warn('MIDI output: '+m.error);
  else if(m.type==='ports'){ports=m;ready();for(let a of accesses)for(let port of a.update()){let e=new Event('statechange');e.port=port;a.onstatechange?.(e);a.dispatchEvent(e);}}
 });
 // The window of the application does not show these by itself.
 const ask=(kind,text)=>{let r=new XMLHttpRequest();r.open('GET','http://'+at('ask')+'?'+kind+'='+encodeURIComponent(text??''),false);try{r.send();return r.responseText==='yes';}catch(e){return false;}};
 window.confirm=text=>ask('confirm',text);window.alert=text=>{ask('alert',text);};
 const log=native.log=text=>tell({type:'log',text:String(text)});
 window.organNative=native;
 window.addEventListener('error',e=>log(e.message+' at line '+e.lineno));window.addEventListener('unhandledrejection',e=>log(e.reason?.message||e.reason));
 window.addEventListener('load',()=>first.then(()=>log('Page ready: '+document.title+' · '+ports.inputs.length+' MIDI inputs, '+ports.outputs.length+' outputs · '+RATE+' Hz')));
})();
