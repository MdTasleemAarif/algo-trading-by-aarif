'use client';
import { useEffect,useRef,useState } from 'react';
import { parseUpstoxQr,verifyUpstoxCode } from '../lib/upstox-qr';

export default function UpstoxQr({onSecret,disabled}:{onSecret:(secret:string)=>void;disabled:boolean}) {
  const [scanning,setScanning]=useState(false),[pending,setPending]=useState(false);
  const [message,setMessage]=useState(''),[error,setError]=useState(''),[code,setCode]=useState('');
  const [verifying,setVerifying]=useState(false),[reading,setReading]=useState(false);
  const video=useRef<HTMLVideoElement>(null),stream=useRef<MediaStream|null>(null);
  const timer=useRef<ReturnType<typeof setTimeout>|null>(null),secret=useRef('');
  const generation=useRef(0),mounted=useRef(true);

  function stopCamera(){
    if(timer.current)clearTimeout(timer.current);
    timer.current=null;
    stream.current?.getTracks().forEach(track=>track.stop());stream.current=null;
    if(video.current)video.current.srcObject=null;
  }
  useEffect(()=>{
    mounted.current=true;
    const visibility=()=>{if(document.hidden){generation.current++;stopCamera();setScanning(false);setReading(false);setVerifying(false);secret.current='';setPending(false);setCode('');}};
    document.addEventListener('visibilitychange',visibility);
    return()=>{mounted.current=false;generation.current++;stopCamera();secret.current='';document.removeEventListener('visibilitychange',visibility);};
  },[]);
  useEffect(()=>{if(disabled){generation.current++;stopCamera();secret.current='';setPending(false);setCode('');setScanning(false);setReading(false);setVerifying(false);}},[disabled]);

  function begin(){
    generation.current++;stopCamera();secret.current='';onSecret('');
    setPending(false);setCode('');setError('');setMessage('');
    return generation.current;
  }
  function found(raw:string){
    stopCamera();setScanning(false);setReading(false);
    try{secret.current=parseUpstoxQr(raw);setPending(true);setMessage('Upstox QR found. Verify it with the current code shown on your phone.');}
    catch(e){setError(e instanceof Error?e.message:'Could not read this Upstox QR.');}
  }
  async function start(){
    const current=begin();setScanning(true);
    try{
      const {default:jsQR}=await import('jsqr');
      if(!mounted.current||current!==generation.current)return;
      if(!navigator.mediaDevices?.getUserMedia)throw new Error('CAMERA_UNAVAILABLE');
      const capture=await navigator.mediaDevices.getUserMedia({video:{width:{ideal:1280},height:{ideal:720}},audio:false});
      if(!mounted.current||current!==generation.current){capture.getTracks().forEach(track=>track.stop());return;}
      stream.current=capture;
      if(!video.current)throw new Error('CAMERA_UNAVAILABLE');
      video.current.srcObject=capture;await video.current.play();
      const canvas=document.createElement('canvas');
      const context=canvas.getContext('2d',{willReadFrequently:true});
      if(!context)throw new Error('CAMERA_UNAVAILABLE');
      function scan(){
        if(!mounted.current||current!==generation.current)return;
        try{
          const frame=video.current;
          if(frame&&frame.readyState>=2&&frame.videoWidth){
            const scale=Math.min(1,1280/Math.max(frame.videoWidth,frame.videoHeight));
            canvas.width=Math.max(1,Math.round(frame.videoWidth*scale));canvas.height=Math.max(1,Math.round(frame.videoHeight*scale));
            context!.drawImage(frame,0,0,canvas.width,canvas.height);
            const pixels=context!.getImageData(0,0,canvas.width,canvas.height);
            const qr=jsQR(pixels.data,canvas.width,canvas.height,{inversionAttempts:'attemptBoth'});
            pixels.data.fill(0);context!.clearRect(0,0,canvas.width,canvas.height);
            if(qr){found(qr.data);qr.binaryData.fill(0);return;}
          }
          timer.current=setTimeout(scan,350);
        }catch{stopCamera();setScanning(false);setError('Camera scanning stopped. Try again or choose a private QR image.');}
      }
      scan();
    }catch{
      if(mounted.current&&current===generation.current){stopCamera();setScanning(false);setError('Camera access was unavailable or denied. Allow the camera in this browser, or choose a private QR image.');}
    }
  }
  async function image(file:File){
    const current=begin();setReading(true);
    let bitmap:ImageBitmap|undefined;
    try{
      if(!['image/png','image/jpeg','image/webp'].includes(file.type)||file.size>6*1024*1024)throw new Error('IMAGE_TYPE');
      const {default:jsQR}=await import('jsqr');
      bitmap=await createImageBitmap(file);
      if(!mounted.current||current!==generation.current)return;
      if(bitmap.width*bitmap.height>25000000)throw new Error('IMAGE_SIZE');
      const scale=Math.min(1,1536/Math.max(bitmap.width,bitmap.height));
      const canvas=document.createElement('canvas');canvas.width=Math.max(1,Math.round(bitmap.width*scale));canvas.height=Math.max(1,Math.round(bitmap.height*scale));
      const context=canvas.getContext('2d',{willReadFrequently:true});
      if(!context)throw new Error('IMAGE_UNAVAILABLE');
      context.drawImage(bitmap,0,0,canvas.width,canvas.height);
      const pixels=context.getImageData(0,0,canvas.width,canvas.height);
      const qr=jsQR(pixels.data,canvas.width,canvas.height,{inversionAttempts:'attemptBoth'});
      pixels.data.fill(0);context.clearRect(0,0,canvas.width,canvas.height);
      if(!qr)throw new Error('NO_QR');
      found(qr.data);qr.binaryData.fill(0);
    }catch{if(mounted.current&&current===generation.current){setReading(false);setError('No readable QR was found. Choose a clear PNG, JPEG or WebP image under 6 MB, or use the camera.');}}
    finally{bitmap?.close();}
  }
  async function verify(){
    const current=generation.current;setVerifying(true);setError('');
    try{
      const valid=await verifyUpstoxCode(secret.current,code);
      if(!mounted.current||current!==generation.current)return;
      if(!valid){setError('The code did not match. Use the current Upstox code and check that your phone and computer use automatic time.');return;}
      onSecret(secret.current);secret.current='';setPending(false);setMessage('Upstox setup key imported and verified. Complete the API key, PIN and owner authorization, then save the link.');
    }catch{if(mounted.current&&current===generation.current)setError('Local code verification was unavailable. Use an up-to-date browser over HTTPS or localhost.');}
    finally{if(mounted.current&&current===generation.current){setCode('');setVerifying(false);}}
  }

  return <div className="notice section">
    <h3>Import Upstox from Google Authenticator</h3>
    <p className="small muted">On your phone: Google Authenticator menu → Transfer codes/accounts → Export codes/accounts. Unlock your phone, select only Upstox, then tap Next. Keep that QR on your phone and show it to your laptop camera.</p>
    <p className="small muted">The QR image and verification code are processed on this device. Only the extracted Upstox key is sent to the backend when you save the secure link. Do not send the QR or code in chat.</p>
    <div className="actions">
      <button type="button" disabled={disabled||scanning||reading||verifying} onClick={start}>Scan Upstox QR with camera</button>
      {scanning&&<button type="button" onClick={()=>{generation.current++;stopCamera();setScanning(false);}}>Stop camera</button>}
    </div>
    <video ref={video} muted playsInline aria-label="Private Upstox QR camera preview" hidden={!scanning} style={{width:'100%',maxWidth:480,marginTop:12}}/>
    <label htmlFor="upstox-qr-image" className="section">Or choose a private Upstox QR image</label>
    <input id="upstox-qr-image" type="file" accept="image/png,image/jpeg,image/webp" disabled={disabled||scanning||reading||verifying} onChange={e=>{const file=e.target.files?.[0];e.target.value='';if(file)image(file);}}/>
    {reading&&<p role="status">Reading QR on this device…</p>}
    {message&&<p role="status">{message}</p>}
    {error&&<p role="alert">{error}</p>}
    {pending&&<div>
      <label htmlFor="upstox-import-code">Current Upstox Google Authenticator code</label>
      <input id="upstox-import-code" type="password" inputMode="numeric" autoComplete="off" value={code} onChange={e=>setCode(e.target.value)} maxLength={6}/>
      <button type="button" disabled={disabled||verifying||!/^[0-9]{6}$/.test(code)} onClick={verify}>Verify and fill Upstox setup secret</button>
    </div>}
  </div>;
}
