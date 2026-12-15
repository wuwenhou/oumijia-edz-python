import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import {
  applyRevocationEvent, claimOfflineDownloadStream, reserveOfflineDownload,
  type OfflineD1Database, type OfflineD1Result, type OfflineD1Statement, type OfflineGrantRow,
} from "../src/offline-lease/store";
import type { OfflineLeaseClaims, RevocationEvent } from "../src/offline-lease/protocol";

class FakeStatement implements OfflineD1Statement {
  values:Array<string|number|null>=[];
  constructor(readonly sql:string,private readonly db:FakeD1){}
  bind(...values:Array<string|number|null>):OfflineD1Statement{this.values=values;return this;}
  all<T>():Promise<OfflineD1Result<T>>{return this.db.query<T>(this.sql,this.values);}
}
class FakeD1 implements OfflineD1Database {
  batches:Array<Array<{sql:string;values:Array<string|number|null>}>>=[];
  responses:Array<Array<OfflineD1Result<unknown>>>=[];
  keyHex="";
  cursor=0;
  streamClaimRow:Record<string,unknown>|null=null;
  currentDownloadRow:Record<string,unknown>|null=null;
  events=new Map<string,{event_id:string;sequence:number}>();
  prepare(sql:string):OfflineD1Statement{return new FakeStatement(sql,this);}
  async query<T>(sql:string,values:Array<string|number|null>):Promise<OfflineD1Result<T>>{
    if(sql.startsWith("UPDATE offline_downloads SET state='STREAMING'"))return {success:true,results:this.streamClaimRow?[this.streamClaimRow as T]:[]};
    if(sql.includes("FROM offline_downloads WHERE download_id"))return {success:true,results:this.currentDownloadRow?[this.currentDownloadRow as T]:[]};
    if(sql.includes("FROM offline_device_keys"))return {success:true,results:this.keyHex?[{public_key_hex:this.keyHex} as T]:[]};
    if(sql.includes("FROM offline_revocation_cursor"))return {success:true,results:[{last_sequence:this.cursor} as T]};
    if(sql.includes("FROM offline_revocation_events WHERE event_id")){
      const e=this.events.get(String(values[0]));return {success:true,results:e?[e as T]:[]};
    }
    if(sql.includes("FROM offline_revocation_events WHERE sequence")){
      const e=[...this.events.values()].find(v=>v.sequence===Number(values[0]));return {success:true,results:e?[e as T]:[]};
    }
    return {success:true,results:[]};
  }
  async batch<T=unknown>(statements:OfflineD1Statement[]):Promise<Array<OfflineD1Result<T>>>{
    const s=statements as FakeStatement[];
    this.batches.push(s.map(x=>({sql:x.sql,values:x.values})));
    if(s.some(x=>x.sql.includes("INSERT INTO offline_revocation_events"))){
      const first=s[0];
      this.events.set(String(first.values[1]),{event_id:String(first.values[1]),sequence:Number(first.values[0])});
      this.cursor=Number(first.values[0]);
    }
    return (this.responses.shift()??[]) as Array<OfflineD1Result<T>>;
  }
}
function ok<T>(results:T[]=[]):OfflineD1Result<T>{return {success:true,results};}
const root=new URL("./fixtures/",import.meta.url);
const lease=JSON.parse(readFileSync(new URL("offline_lease_v2_golden.json",root),"utf8"));
const rev=JSON.parse(readFileSync(new URL("revocation_event_v1_golden.json",root),"utf8"));
const claims=lease.payload as OfflineLeaseClaims;
const event=rev.event as RevocationEvent;
const grant:OfflineGrantRow={
  grant_id:claims.grant_id,lease_id:claims.lease_id,license_id:claims.sub,device_hash:claims.dev,
  plan:claims.plan,period_start:claims.period_start,period_end:claims.period_end,period_index:claims.period_index,
  credits_granted:claims.credits_granted,issued_at:claims.iat,expires_at:claims.exp,state:"ACTIVE",
};
function base64url(bytes:Uint8Array):string{
  return btoa(String.fromCharCode(...bytes)).replace(/=/g,"").replace(/\+/g,"-").replace(/\//g,"_");
}
async function signedProof(now:number):Promise<{publicKey:string;signature:string}>{
  const pair=await crypto.subtle.generateKey({name:"Ed25519"},true,["sign","verify"]) as CryptoKeyPair;
  const pub=new Uint8Array(await crypto.subtle.exportKey("raw",pair.publicKey));
  const msg=new TextEncoder().encode(
    "oumj-device-proof1\n"+claims.grant_id+"\ndownload-0001\nnonce-demo-0001\n"+String(now),
  );
  const sig=new Uint8Array(await crypto.subtle.sign({name:"Ed25519"},pair.privateKey,msg));
  return {publicKey:[...pub].map(b=>b.toString(16).padStart(2,"0")).join(""),signature:base64url(sig)};
}
async function signedSequenceTwo():Promise<RevocationEvent>{
  const seedHex=String(rev.test_only_private_seed_hex);
  const publicHex=String(rev.public_key_hex);
  const seedParts=seedHex.match(/.{2}/g) ?? [];
  const publicParts=publicHex.match(/.{2}/g) ?? [];
  const seed=new Uint8Array(seedParts.map((part:string)=>Number.parseInt(part,16)));
  const x=new Uint8Array(publicParts.map((part:string)=>Number.parseInt(part,16)));
  const jwk={kty:"OKP",crv:"Ed25519",d:base64url(seed),x:base64url(x),ext:true,key_ops:["sign"]};
  const key=await crypto.subtle.importKey("jwk",jwk,{name:"Ed25519"},false,["sign"]);
  const e={...event,sequence:2};
  const msg=new TextEncoder().encode([
    "oumj-revocation1",e.grant_id,e.lease_id,e.license_id,e.device_hash,e.revoked_at,e.reason,"2",
  ].join("\n"));
  e.signature=base64url(new Uint8Array(await crypto.subtle.sign({name:"Ed25519"},key,msg)));
  return e;
}

describe("Offline Lease D1 reservation candidate",()=>{
  it("uses one atomic D1 batch for nonce consumption and conditional quota insert",async()=>{
    const db=new FakeD1(); const now=1800000010; const proof=await signedProof(now); db.keyHex=proof.publicKey;
    db.responses.push([ok(),ok([grant])]);
    db.responses.push([
      ok(),ok(),ok([{nonce:"nonce-demo-0001"}]),ok([{download_id:"download-0001",state:"RESERVED"}]),
      ok([{
        download_id:"download-0001",grant_id:grant.grant_id,lease_id:grant.lease_id,license_id:grant.license_id,
        device_hash:grant.device_hash,period_index:grant.period_index,object_key:"sha256/aa/item",
        expected_sha256:"a".repeat(64),expected_size_bytes:100,state:"RESERVED",reserved_at:now,
        reservation_expires_at:now+1800,sha256:null,size_bytes:null,completed_at:null,failure_code:null,
      }]),
    ]);
    const result=await reserveOfflineDownload(db,{
      claims,downloadId:"download-0001",objectKey:"sha256/aa/item",expectedSha256:"a".repeat(64),
      expectedSizeBytes:100,proof:{nonce:"nonce-demo-0001",timestamp:String(now),signature:proof.signature},nowSeconds:now,
    });
    expect(result.state).toBe("RESERVED");
    expect(db.batches).toHaveLength(2);
    const reserveBatch=db.batches[1];
    expect(reserveBatch).toHaveLength(5);
    expect(reserveBatch[0].sql).toContain("state='RESERVED'");
    expect(reserveBatch[0].sql).not.toContain("state IN");
    expect(reserveBatch[0].sql).toContain("reservation_expires_at<=?");
    expect(reserveBatch[2].sql).toContain("ON CONFLICT(nonce) DO NOTHING");
    expect(reserveBatch[3].sql).toContain("COUNT(*)");
    expect(reserveBatch[3].sql).toContain("state IN ('RESERVED','STREAMING','COMMITTED')");
    expect(reserveBatch[3].sql).toContain("ON CONFLICT(download_id) DO UPDATE");
  });
  it("consumes an already-used proof nonce as replay before reservation",async()=>{
    const db=new FakeD1();const now=1800000010;const proof=await signedProof(now);db.keyHex=proof.publicKey;
    db.responses.push([ok(),ok([grant])]);
    db.responses.push([ok(),ok(),ok(),ok(),ok()]);
    await expect(reserveOfflineDownload(db,{
      claims,downloadId:"download-0001",objectKey:"sha256/aa/item",expectedSha256:"a".repeat(64),
      expectedSizeBytes:100,proof:{nonce:"nonce-demo-0001",timestamp:String(now),signature:proof.signature},nowSeconds:now,
    })).rejects.toMatchObject({code:"REPLAY_DETECTED"});
  });
});
describe("Offline Lease single-stream claim",()=>{
  it("permits one RESERVED-to-STREAMING claim",async()=>{
    const db=new FakeD1();
    db.streamClaimRow={download_id:"download-0001",state:"STREAMING"};
    await expect(claimOfflineDownloadStream(db,"download-0001",1800000010))
      .resolves.toMatchObject({state:"STREAMING"});
  });
  it("rejects a second concurrent stream for the same download ID",async()=>{
    const db=new FakeD1();
    db.currentDownloadRow={download_id:"download-0001",state:"STREAMING"};
    await expect(claimOfflineDownloadStream(db,"download-0001",1800000010))
      .rejects.toMatchObject({code:"DOWNLOAD_IN_PROGRESS"});
  });
  it("does not stream a previously committed download again",async()=>{
    const db=new FakeD1();
    db.currentDownloadRow={download_id:"download-0001",state:"COMMITTED"};
    await expect(claimOfflineDownloadStream(db,"download-0001",1800000010))
      .rejects.toMatchObject({code:"DOWNLOAD_ALREADY_COMPLETED"});
  });
});
describe("Revocation event D1 ordering",()=>{
  it("holds a signed sequence gap without advancing the cursor",async()=>{
    const db=new FakeD1();const gap=await signedSequenceTwo();
    await expect(applyRevocationEvent(db,rev.public_key_hex,gap,1800000010)).resolves.toBe("gap");
    expect(db.cursor).toBe(0);
    expect(db.batches).toHaveLength(0);
  });
  it("rejects a tampered ID before any database dedupe",async()=>{
    const db=new FakeD1();const bad={...event,event_id:"rev_"+"0".repeat(64)};
    await expect(applyRevocationEvent(db,rev.public_key_hex,bad,1800000010))
      .rejects.toMatchObject({code:"REVOCATION_EVENT_ID_MISMATCH"});
    expect(db.batches).toHaveLength(0);
  });
});
