import assert from 'node:assert/strict';
import test from 'node:test';
import {parseUpstoxQr,verifyUpstoxCode} from '../lib/upstox-qr.ts';

// Public synthetic test credentials. Never a real Upstox account or QR.
const secret='GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ';
const bytes=Buffer.from('12345678901234567890');
const uri=`otpauth://totp/Upstox:unit-test?secret=${secret}&issuer=Upstox`;
function integer(number){const out=[];do{let byte=number&127;number=Math.floor(number/128);if(number)byte|=128;out.push(byte);}while(number);return Buffer.from(out);}
function field(key,value){return typeof value==='number'?Buffer.concat([integer(key*8),integer(value)]):Buffer.concat([integer(key*8+2),integer(value.length),value]);}
function account({issuer='Upstox',algorithm=1,digits=1,type=2,name='synthetic-unit-account',key=bytes}={}){
  return Buffer.concat([field(1,key),field(2,Buffer.from(name)),field(3,Buffer.from(issuer)),field(4,algorithm),field(5,digits),field(6,type)]);
}
function migration({accounts=[account()],version=1,size=1,index=0,extra=[]}={}){
  const payload=Buffer.concat([...accounts.map(a=>field(1,a)),field(2,version),field(3,size),field(4,index),...extra]);
  return 'otpauth-migration://offline?data='+encodeURIComponent(payload.toString('base64'));
}
test('imports standard Upstox setup QR with SHA1, six digits and thirty seconds',()=>{
  assert.equal(parseUpstoxQr(uri),secret);
  assert.equal(parseUpstoxQr(uri+'&algorithm=SHA1&digits=6&period=30'),secret);
  assert.equal(parseUpstoxQr(uri.replace('&issuer=Upstox','')),secret);
});
test('imports single-account Google Authenticator export',()=>{
  assert.equal(parseUpstoxQr(migration()),secret);
  assert.equal(parseUpstoxQr(migration({extra:[field(5,0xffffffff)]})),secret);
});
test('never imports unrelated, multiple or unlabelled accounts',()=>{
  for(const raw of [uri.replaceAll('Upstox','Other'),migration({accounts:[account({issuer:'Other'})]}),migration({accounts:[account(),account()]}),migration({accounts:[account({issuer:'',name:'unlabelled'})]})])assert.throws(()=>parseUpstoxQr(raw),/Upstox/);
});
test('rejects HOTP, unsupported algorithms, digit counts and periods',()=>{
  for(const raw of [uri.replace('//totp/','//hotp/'),uri+'&algorithm=SHA256',uri+'&digits=8',uri+'&period=60',migration({accounts:[account({algorithm:2})]}),migration({accounts:[account({digits:2})]}),migration({accounts:[account({type:1})]})])assert.throws(()=>parseUpstoxQr(raw));
});
test('rejects duplicate fields, batches and ambiguous format versions',()=>{
  for(const raw of [uri+'&secret='+secret,uri+'&issuer=Other',migration({version:2}),migration({size:2}),migration({index:1}),migration({extra:[field(2,1)]}),migration({accounts:[Buffer.concat([account(),field(1,bytes)])]})])assert.throws(()=>parseUpstoxQr(raw));
});
test('rejects short secrets, malformed protobuf, oversized input and external URLs safely',()=>{
  const inputs=['https://example.test/?secret='+secret,uri.replace(secret,'ABC'),uri.replace(secret,secret+'B'),'otpauth-migration://offline?data=/////w==','otpauth-migration://offline?data=Cv///w==','sensitive-input:'+secret,'x'.repeat(12289),migration({accounts:[account({key:Buffer.alloc(3)})]})];
  for(const input of inputs){let error;try{parseUpstoxQr(input);}catch(caught){error=caught;}assert.ok(error);assert.ok(!error.message.includes(secret));assert.ok(!error.message.includes('sensitive-input'));}
});
test('local TOTP verification matches RFC 6238 SHA1 vectors and clock window',async()=>{
  assert.equal(await verifyUpstoxCode(secret,'287082',59000),true);
  assert.equal(await verifyUpstoxCode(secret,'081804',1111111109000),true);
  assert.equal(await verifyUpstoxCode(secret,'287082',89000),true);
  assert.equal(await verifyUpstoxCode(secret,'287082',120000),false);
  for(const value of ['12345','1234567','abcdef',''])assert.equal(await verifyUpstoxCode(secret,value,59000),false);
  assert.equal(await verifyUpstoxCode(secret,'000000',59000),false);
});
