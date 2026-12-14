// Parse only in the browser. Never navigate to, log or upload a QR payload.
const alphabet='ABCDEFGHIJKLMNOPQRSTUVWXYZ234567';
const invalid=()=>new Error('This QR could not be read as a supported Upstox authenticator account.');

function encodeBase32(bytes:Uint8Array):string {
  if(bytes.length<10||bytes.length>64)throw invalid();
  let bits=0,value=0,result='';
  for(const byte of bytes){value=(value<<8)|byte;bits+=8;while(bits>=5){result+=alphabet[(value>>>(bits-5))&31];bits-=5;}}
  if(bits)result+=alphabet[(value<<(5-bits))&31];
  return result;
}

function decodeBase32(input:string):Uint8Array<ArrayBuffer> {
  const secret=input.replace(/\s/g,'').toUpperCase().replace(/=+$/,'');
  if(secret.length<16||secret.length>104||!/^[A-Z2-7]+$/.test(secret))throw invalid();
  const bytes:number[]=[];let bits=0,value=0;
  for(const char of secret){value=(value<<5)|alphabet.indexOf(char);bits+=5;if(bits>=8){bytes.push((value>>>(bits-8))&255);bits-=8;}}
  if(bits&&(value&((1<<bits)-1)))throw invalid();
  const decoded=new Uint8Array(bytes);
  if(encodeBase32(decoded)!==secret)throw invalid();
  return decoded;
}

type WireValue=number|Uint8Array;
function protobuf(bytes:Uint8Array):Map<number,WireValue[]> {
  if(bytes.length>8192)throw invalid();
  let offset=0,count=0;
  const fields=new Map<number,WireValue[]>();
  function integer():number {
    let number=0;
    for(let shift=0;shift<70;shift+=7){
      if(offset>=bytes.length)throw invalid();
      const byte=bytes[offset++];
      if(shift===63&&byte>1)throw invalid();
      number+=(byte&127)*2**shift;
      if(!(byte&128))return number;
    }
    throw invalid();
  }
  while(offset<bytes.length){
    if(++count>64)throw invalid();
    const tag=integer();
    if(!Number.isSafeInteger(tag)||tag<8||tag>0xffffffff)throw invalid();
    const field=Math.floor(tag/8),wire=tag&7;
    let value:WireValue;
    if(wire===0)value=integer();
    else if(wire===2){const size=integer();if(!Number.isSafeInteger(size)||size<0||offset+size>bytes.length)throw invalid();value=bytes.slice(offset,offset+size);offset+=size;}
    else if(wire===1||wire===5){offset+=wire===1?8:4;if(offset>bytes.length)throw invalid();continue;}
    else throw invalid();
    fields.set(field,[...(fields.get(field)??[]),value]);
  }
  return fields;
}

function one(fields:Map<number,WireValue[]>,key:number):WireValue|undefined {
  const values=fields.get(key)??[];
  if(values.length>1)throw invalid();
  return values[0];
}

function isUpstox(issuer:string,name:string):boolean {
  const provider=issuer.trim().toLowerCase();
  return provider==='upstox'||(!provider&&/^upstox(?:\s*:|$)/i.test(name.trim()));
}

export function parseUpstoxQr(raw:string):string {
  try {
    if(raw.length>12288)throw invalid();
    const url=new URL(raw);
    if(url.username||url.password||url.port||url.hash)throw invalid();
    if(url.protocol==='otpauth:'&&url.hostname==='totp'){
      for(const key of ['secret','issuer','algorithm','digits','period'])if(url.searchParams.getAll(key).length>1)throw invalid();
      const issuer=url.searchParams.get('issuer')??'',name=decodeURIComponent(url.pathname.slice(1));
      if(!isUpstox(issuer,name))throw new Error('Select only your Upstox account when exporting from Google Authenticator.');
      if((url.searchParams.get('algorithm')??'SHA1').toUpperCase()!=='SHA1'||(url.searchParams.get('digits')??'6')!=='6'||(url.searchParams.get('period')??'30')!=='30')throw invalid();
      return encodeBase32(decodeBase32(url.searchParams.get('secret')??''));
    }
    if(url.protocol!=='otpauth-migration:'||url.hostname!=='offline'||!['','/'].includes(url.pathname)||url.searchParams.getAll('data').length!==1)throw invalid();
    let data=(url.searchParams.get('data')??'').replace(/ /g,'+').replace(/-/g,'+').replace(/_/g,'/');
    if(!data||!/^[A-Za-z0-9+/]+={0,2}$/.test(data))throw invalid();
    data+='='.repeat((4-data.length%4)%4);
    const message=protobuf(Uint8Array.from(atob(data),char=>char.charCodeAt(0)));
    const accounts=message.get(1)??[];
    if(accounts.length!==1||!(accounts[0] instanceof Uint8Array))throw new Error('Export only one account: Upstox. Leave every other account unselected.');
    if(one(message,2)!==1||(one(message,3)??1)!==1||(one(message,4)??0)!==0)throw new Error('Export only your Upstox account as a single QR code.');
    const account=protobuf(accounts[0]);
    const secret=one(account,1),name=one(account,2),issuer=one(account,3);
    if(!(secret instanceof Uint8Array)||!(name instanceof Uint8Array)||(issuer!==undefined&&!(issuer instanceof Uint8Array)))throw invalid();
    const decoder=new TextDecoder('utf-8',{fatal:true});
    if(!isUpstox(issuer?decoder.decode(issuer):'',decoder.decode(name)))throw new Error('Select only your Upstox account when exporting from Google Authenticator.');
    if(one(account,4)!==1||one(account,5)!==1||one(account,6)!==2)throw invalid();
    return encodeBase32(secret);
  } catch(error) {
    // Never expose URL parser errors containing the original secret-bearing URI.
    const safe=['Select only your Upstox account when exporting from Google Authenticator.','Export only one account: Upstox. Leave every other account unselected.','Export only your Upstox account as a single QR code.'];
    if(error instanceof Error&&safe.includes(error.message))throw error;
    throw invalid();
  }
}

export async function verifyUpstoxCode(secret:string,code:string,at=Date.now()):Promise<boolean> {
  if(!/^[0-9]{6}$/.test(code)||!Number.isFinite(at)||at<0)return false;
  const bytes=decodeBase32(secret);
  try {
    const key=await crypto.subtle.importKey('raw',bytes,{name:'HMAC',hash:'SHA-1'},false,['sign']);
    for(const delta of [-1,0,1]){
      const counter=Math.floor(at/30000)+delta;
      if(counter<0)continue;
      const buffer=new ArrayBuffer(8),view=new DataView(buffer);
      view.setUint32(0,Math.floor(counter/2**32));view.setUint32(4,counter>>>0);
      const digest=new Uint8Array(await crypto.subtle.sign('HMAC',key,buffer));
      const offset=digest[19]&15;
      const number=(((digest[offset]&127)<<24)|(digest[offset+1]<<16)|(digest[offset+2]<<8)|digest[offset+3])%1000000;
      if(String(number).padStart(6,'0')===code)return true;
    }
    return false;
  } finally {bytes.fill(0);}
}
