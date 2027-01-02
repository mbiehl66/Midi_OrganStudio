// Added to the page by the option --script: checks in the window of the application what only works together.
window.addEventListener('load',async()=>{
 const wait=ms=>new Promise(r=>setTimeout(r,ms)),log=organNative.log;
 const until=async(what,f)=>{for(let i=0;i<100;i++){if(await f())return;await wait(50);}throw Error('no '+what);};
 const done={list:[],push(x){this.list.push(x);log('· '+x);},join(s){return this.list.join(s);}};
 try{
  await until('connection',()=>organNative.status);
  // A recording goes through decoding, preparation, the program and its player.
  const rate=organNative.rate,n=rate,wav=new DataView(new ArrayBuffer(44+2*n)),put=(at,s)=>[...s].forEach((c,i)=>wav.setUint8(at+i,c.charCodeAt(0)));
  put(0,'RIFF');wav.setUint32(4,36+2*n,true);put(8,'WAVEfmt ');wav.setUint32(16,16,true);wav.setUint16(20,1,true);wav.setUint16(22,1,true);
  wav.setUint32(24,rate,true);wav.setUint32(28,2*rate,true);wav.setUint16(32,2,true);wav.setUint16(34,16,true);put(36,'data');wav.setUint32(40,2*n,true);
  for(let i=0;i<n;i++)wav.setInt16(44+2*i,16000*Math.sin(2*Math.PI*200*i/rate),true);
  const buffer=await goDecoder().decodeAudioData(wav.buffer);done.push('decoded '+buffer.duration.toFixed(2)+' s');
  const sound=await sampleWork('sound',{channels:[buffer.getChannelData(0)],rate:buffer.sampleRate,loop:null,mark:null,tail:null,cents:0,smooth:true,hz:200});
  await goStartEngine();await goEngine.port.postMessage({type:'sound',key:'test',sound});
  goEngine.port.postMessage({type:'play',on:[{id:'a',key:'test',out:0,level:.01}],off:[]});
  // Without a loudspeaker, as on some test computers, nothing can sound.
  await until('state of the sound output',()=>organNative.status.error||organNative.status.voices);
  if(organNative.status.error)done.push('no sound output: '+organNative.status.error);
  else{
   await until('sound',()=>organNative.status.peak>.001);done.push('played on '+organNative.status.device+' with '+(organNative.status.buffer*1000).toFixed(1)+' ms');
   goEngine.port.postMessage({type:'play',on:[],off:['a']});await until('end of the sound',()=>!organNative.status.voices);
  }
  // An Eminent voice, in a table as the page makes it.
  if(!organNative.status.error){
   let a=Float32Array.from({length:4096},(_,i)=>Math.sin(2*Math.PI*i/4096));
   organNative.tone(1,{type:'table',table:1e6,a,b:new Float32Array(4096)});organNative.echo(impulse(new OfflineAudioContext(2,1,rate)));
   goNativeMix();organNative.tone(1,{type:'on',id:1e6,table:1e6,freq:220,attack:.02,chiff:.02,release:.05,level:.01,blevel:0,shape:'speech10'});
   await until('Eminent voice',()=>organNative.status.voices);organNative.tone(1,{type:'off',id:1e6});await until('end of the Eminent voice',()=>!organNative.status.voices);done.push('Eminent voice');
  }
  // Full chords: 200 Eminent voices and 300 recordings, struck again four times a second. What it takes is only reported.
  if(!organNative.status.error){
   organNative.post({type:'opened'});let most=0,load=0;
   for(let chord=0;chord<12;chord++){
    let ids=Array.from({length:300},(_,i)=>'c'+chord+'-'+i);
    goEngine.port.postMessage({type:'play',on:ids.map(id=>({id,key:'test',out:0,level:.0005})),off:[]});
    for(let i=0;i<200;i++)organNative.tone(i%3,{type:'on',id:2e6+chord*1000+i,table:1e6,freq:110+i*7,attack:.03,chiff:.05,release:.08,level:.0005,blevel:.3,shape:'speech10'});
    for(let i=0;i<4;i++){await wait(50);most=Math.max(most,organNative.status.voices);load=Math.max(load,organNative.status.load);}
    goEngine.port.postMessage({type:'play',on:[],off:ids});for(let i=0;i<200;i++)organNative.tone(i%3,{type:'off',id:2e6+chord*1000+i});await wait(50);
   }
   if(most<400)throw Error('only '+most+' voices in a full chord');
   let s=organNative.status;done.push('full chords with '+most+' voices: '+Math.round(load*100)+'% of a processor, '+s.dropouts+' dropouts, '+(s.buffer*1000).toFixed(1)+' ms after the key');
  }
  // MIDI there and back. The page has connected by itself.
  await until('MIDI',()=>midi?.outputs.get('test-loop'));
  let got=null,port=(await navigator.requestMIDIAccess()).inputs.get('test-loop');port.onmidimessage=e=>got=[...e.data];
  midi.outputs.get('test-loop').send([145,60,100]);await until('MIDI message',()=>got);
  if(got.join()!=='145,60,100')throw Error('wrong MIDI message '+got);
  done.push('MIDI');
  // The sound of the Eminent and Aeolus voices, in the page.
  audio();if(!organNative.status.error)await until('sound in the page',()=>ctx.state==='running'&&ctx.currentTime>.1);
  await startSoundEngine('test-engine','registerProcessor("test-engine",class extends AudioWorkletProcessor{process(){return true;}});');done.push('page sound '+ctx.state+(ctx.audioWorklet?', worklet':''));
  log('Test passed: '+done.join(', '));
 }catch(e){log('Test failed: '+e.message+' after '+done.join(', '));}
});
