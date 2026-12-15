import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import {
  OfflineLeaseError, canonicalJson, computeRevocationEventId, deviceProofMessage,
  verifyDeviceProof, verifyOfflineLease, verifyRevocationEvent, type RevocationEvent,
} from "../src/offline-lease/protocol";

const base = new URL("./fixtures/", import.meta.url);
const lease = JSON.parse(readFileSync(new URL("offline_lease_v2_golden.json",base),"utf8"));
const revocation = JSON.parse(readFileSync(new URL("revocation_event_v1_golden.json",base),"utf8"));
function fromBase64Url(s: string): Uint8Array {
  const p = s.replace(/-/g,"+").replace(/_/g,"/") + "=".repeat((4-s.length%4)%4);
  return Uint8Array.from(atob(p),(c)=>c.charCodeAt(0));
}
function toBase64Url(bytes: Uint8Array): string {
  return btoa(String.fromCharCode(...bytes)).replace(/=/g,"").replace(/\+/g,"-").replace(/\//g,"_");
}

describe("Offline Lease v2 golden vector", () => {
  it("verifies exact canonical payload bytes and Ed25519 signature", async () => {
    const claims = await verifyOfflineLease(lease.token,{
      resolveKey:(kid)=>kid===lease.kid?lease.public_key_hex:null,
      nowSeconds:lease.payload.iat+10,
    });
    expect(claims.v).toBe(2);
    expect(claims.credits_granted).toBe(30);
    expect("credits_remaining" in claims).toBe(false);
    expect(canonicalJson(claims)).toBe(new TextDecoder().decode(fromBase64Url(lease.payload_base64url_no_padding)));
  });
  it("rejects tampered signature, unknown kid and expiry", async () => {
    const p=lease.token.split(".");
    const bad=p[0]+"."+p[1]+"."+(p[2][0]==="A"?"B":"A")+p[2].slice(1);
    await expect(verifyOfflineLease(bad,{resolveKey:()=>lease.public_key_hex,nowSeconds:lease.payload.iat+10}))
      .rejects.toMatchObject({code:"LEASE_INVALID_SIGNATURE"});
    await expect(verifyOfflineLease(lease.token,{resolveKey:()=>null,nowSeconds:lease.payload.iat+10}))
      .rejects.toMatchObject({code:"LEASE_UNKNOWN_KID"});
    await expect(verifyOfflineLease(lease.token,{resolveKey:()=>lease.public_key_hex,nowSeconds:lease.payload.exp}))
      .rejects.toMatchObject({code:"LEASE_EXPIRED"});
  });
  it("checks expected device binding", async () => {
    await expect(verifyOfflineLease(lease.token,{
      resolveKey:()=>lease.public_key_hex,expectedDeviceHash:"different-device",nowSeconds:lease.payload.iat+10,
    })).rejects.toMatchObject({code:"LEASE_DEVICE_MISMATCH"});
  });
});

describe("Revocation event v1 golden", () => {
  const event=revocation.event as RevocationEvent;
  it("verifies signature and deterministic event_id",async()=>{
    const result=await verifyRevocationEvent(revocation.public_key_hex,event);
    expect(result.event_id).toBe(await computeRevocationEventId(event));
  });
  it("rejects a tampered ID or signed identity field before dedupe",async()=>{
    await expect(verifyRevocationEvent(revocation.public_key_hex,{...event,event_id:"rev_"+"0".repeat(64)}))
      .rejects.toMatchObject({code:"REVOCATION_EVENT_ID_MISMATCH"});
    await expect(verifyRevocationEvent(revocation.public_key_hex,{...event,reason:"forged"}))
      .rejects.toMatchObject({code:"REVOCATION_EVENT_ID_MISMATCH"});
  });
  it("rejects a changed sequence although it is excluded from event_id",async()=>{
    await expect(verifyRevocationEvent(revocation.public_key_hex,{...event,sequence:2}))
      .rejects.toMatchObject({code:"REVOCATION_SIGNATURE_INVALID"});
  });
});

describe("Device proof v1",()=>{
  it("uses exact UTF-8 LF bytes and verifies Ed25519 proof of possession",async()=>{
    const pair=await crypto.subtle.generateKey({name:"Ed25519"},true,["sign","verify"]) as CryptoKeyPair;
    const pub=new Uint8Array(await crypto.subtle.exportKey("raw",pair.publicKey));
    const pubHex=[...pub].map((b)=>b.toString(16).padStart(2,"0")).join("");
    const message=deviceProofMessage("gr_demo_0001","download-0001","nonce-demo-0001","1800000000");
    expect(new TextDecoder().decode(message)).toBe(
      "oumj-device-proof1\ngr_demo_0001\ndownload-0001\nnonce-demo-0001\n1800000000",
    );
    const signature=toBase64Url(new Uint8Array(await crypto.subtle.sign({name:"Ed25519"},pair.privateKey,message)));
    await expect(verifyDeviceProof(pubHex,{
      grantId:"gr_demo_0001",downloadId:"download-0001",nonce:"nonce-demo-0001",
      timestamp:"1800000000",signature,nowSeconds:1800000001,
    })).resolves.toBeUndefined();
    await expect(verifyDeviceProof(pubHex,{
      grantId:"gr_demo_0001",downloadId:"download-0002",nonce:"nonce-demo-0001",
      timestamp:"1800000000",signature,nowSeconds:1800000001,
    })).rejects.toMatchObject({code:"INVALID_DEVICE_PROOF"});
    await expect(verifyDeviceProof(pubHex,{
      grantId:"gr_demo_0001",downloadId:"download-0001",nonce:"nonce-demo-0001",
      timestamp:"1800000000",signature,nowSeconds:1800000121,
    })).rejects.toMatchObject({code:"DEVICE_PROOF_STALE"});
  });
});
