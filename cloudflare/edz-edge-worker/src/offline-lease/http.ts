import { verifyInternalHmacRequest, InternalHmacError, type InternalHmacEnv } from "../auth/internal-hmac";
import { assertCanonicalBlobObjectKey, InvalidObjectKeyError } from "../storage/object-key";
import { authorizeAndReserveOfflineDownload, offlineErrorResponse, streamReservedOfflineDownload, type OfflineR2Bucket } from "./download";
import { registerOfflineDeviceKeyFromTrustedService, OfflineStoreError, type OfflineD1Database } from "./store";
import { OfflineLeaseError } from "./protocol";
import type { CatalogD1Database } from "../catalog/repository";
export interface OfflineLeaseHttpEnv {
  APP_ENV?: string; DB?: CatalogD1Database; EDZ_BUCKET?: OfflineR2Bucket;
  OFFLINE_LEASE_PUBLIC_KEYS_JSON?: string; INTERNAL_HMAC_SECRET?: string; INTERNAL_HMAC_PREVIOUS_SECRET?: string;
}
type CatalogObjectRow = { version_id:string; object_key:string; sha256:string; size_bytes:number };
function json(status:number,code:string,retryable=false,data:unknown=null):Response {
  const requestId=crypto.randomUUID();
  const success=status>=200&&status<300;
  const envelope={
    api_version:1,
    request_id:requestId,
    data:success?data:null,
    error:success?null:{code,message:code,retryable,details:null},
  };
  return new Response(JSON.stringify(envelope),{status,headers:{
    "content-type":"application/json; charset=utf-8","cache-control":"no-store",
    "x-content-type-options":"nosniff","x-request-id":requestId}});
}
function asOfflineDb(env:OfflineLeaseHttpEnv):OfflineD1Database {
  if(!env.DB) throw new OfflineStoreError("OFFLINE_D1_UNAVAILABLE",503,true);
  return env.DB as unknown as OfflineD1Database;
}
function parsePublicKeys(raw:string|undefined):Record<string,string> {
  if(!raw||raw.length>16384) throw new OfflineLeaseError("LEASE_KEYS_NOT_CONFIGURED");
  let value:unknown; try {value=JSON.parse(raw);} catch {throw new OfflineLeaseError("LEASE_KEYS_NOT_CONFIGURED");}
  if(!value||typeof value!=="object"||Array.isArray(value)) throw new OfflineLeaseError("LEASE_KEYS_NOT_CONFIGURED");
  const result:Record<string,string>={};
  for(const [kid,key] of Object.entries(value as Record<string,unknown>)) {
    if(!/^[A-Za-z0-9_-]{1,64}$/.test(kid)||typeof key!=="string"||!/^[0-9a-f]{64}$/.test(key))
      throw new OfflineLeaseError("LEASE_KEYS_NOT_CONFIGURED");
    result[kid]=key;
  }
  if(Object.keys(result).length===0) throw new OfflineLeaseError("LEASE_KEYS_NOT_CONFIGURED");
  return result;
}
async function resolveCatalogObject(db:OfflineD1Database,versionId:string):Promise<CatalogObjectRow> {
  const sql=[
    "SELECT av.version_id,b.object_key,av.sha256,av.size_bytes FROM artifact_versions av",
    "JOIN catalog_artifacts ca ON ca.catalog_artifact_id=av.catalog_artifact_id",
    "JOIN catalog_publications cp ON cp.catalog_artifact_id=ca.catalog_artifact_id",
    "JOIN blob_objects b ON b.blob_id=av.blob_id AND b.sha256=av.sha256 AND b.size_bytes=av.size_bytes",
    "WHERE av.version_id=? AND av.version_state='ACTIVE' AND ca.lifecycle_state='ACTIVE'",
    "AND cp.publication_state='RECORDED' AND b.object_state='AVAILABLE'",
    "AND b.verified_sha256=av.sha256 AND b.verified_size_bytes=av.size_bytes LIMIT 1"
  ].join(" ");
  const result=await db.prepare(sql).bind(versionId).all<CatalogObjectRow>();
  if(!result.success) throw new OfflineStoreError("CATALOG_UNAVAILABLE",503,true);
  const row=result.results[0]; if(!row) throw new OfflineStoreError("VERSION_NOT_AVAILABLE",404);
  try {assertCanonicalBlobObjectKey(row.object_key,row.sha256);}
  catch(error) {if(error instanceof InvalidObjectKeyError) throw new OfflineStoreError("CATALOG_OBJECT_INVALID",503); throw error;}
  if(!Number.isSafeInteger(row.size_bytes)||row.size_bytes<=0) throw new OfflineStoreError("CATALOG_OBJECT_INVALID",503);
  return row;
}
function parseDownloadBody(raw:string):{versionId:string;downloadId:string} {
  if(raw.length>2048) throw new OfflineStoreError("INVALID_DOWNLOAD_REQUEST",413);
  let value:unknown; try {value=JSON.parse(raw);} catch {throw new OfflineStoreError("INVALID_DOWNLOAD_REQUEST",400);}
  if(!value||typeof value!=="object"||Array.isArray(value)) throw new OfflineStoreError("INVALID_DOWNLOAD_REQUEST",400);
  const body=value as Record<string,unknown>;
  if(Object.keys(body).some(k=>k!=="version_id"&&k!=="download_id")||
    typeof body.version_id!=="string"||!/^[A-Za-z0-9_-]{8,128}$/.test(body.version_id)||
    typeof body.download_id!=="string"||!/^[A-Za-z0-9_-]{8,128}$/.test(body.download_id))
    throw new OfflineStoreError("INVALID_DOWNLOAD_REQUEST",400);
  return {versionId:body.version_id,downloadId:body.download_id};
}
/** Client sends only version_id/download_id; metadata and R2 object key come from trusted D1. */
export async function handleOfflineDownloadRequest(request:Request,env:OfflineLeaseHttpEnv):Promise<Response> {
  if(request.method!=="POST") return json(405,"METHOD_NOT_ALLOWED");
  if(!env.DB) return json(503,"OFFLINE_D1_UNAVAILABLE",true);
  if(!env.EDZ_BUCKET) return json(503,"R2_UNAVAILABLE",true);
  if(request.headers.has("range")) return json(416,"RANGE_NOT_SUPPORTED");
  try {
    const {versionId,downloadId}=parseDownloadBody(await request.text());
    const leaseToken=request.headers.get("X-OUMIJIA-Offline-Lease")??"";
    const signature=request.headers.get("X-OUMIJIA-Device-Proof")??"";
    const nonce=request.headers.get("X-OUMIJIA-Device-Nonce")??"";
    const timestamp=request.headers.get("X-OUMIJIA-Device-Timestamp")??"";
    if(!leaseToken||!signature||!nonce||!timestamp) throw new OfflineStoreError("DEVICE_PROOF_REQUIRED",401);
    const keys=parsePublicKeys(env.OFFLINE_LEASE_PUBLIC_KEYS_JSON);
    const db=asOfflineDb(env); const asset=await resolveCatalogObject(db,versionId);
    const {reservation}=await authorizeAndReserveOfflineDownload({db,leaseToken,
      resolvePublicKey:kid=>keys[kid]??null,downloadId,objectKey:asset.object_key,
      expectedSha256:asset.sha256,expectedSizeBytes:asset.size_bytes,proof:{nonce,timestamp,signature}});
    return await streamReservedOfflineDownload({db,bucket:env.EDZ_BUCKET,reservation});
  } catch(error) {
    if(error instanceof OfflineStoreError) return json(error.status,error.code,error.retryable);
    if(error instanceof OfflineLeaseError) {
      const status=error.code==="LEASE_EXPIRED"?401:error.code==="LEASE_KEYS_NOT_CONFIGURED"?503:403;
      return json(status,error.code,status===503);
    }
    return offlineErrorResponse(error);
  }
}
/** HMAC-authenticated Backend -> Worker device-key sync; never customer-accessible. */
export async function handleDeviceKeySyncRequest(request:Request,env:OfflineLeaseHttpEnv):Promise<Response> {
  if(request.method!=="POST") return json(405,"METHOD_NOT_ALLOWED");
  if(!env.DB) return json(503,"OFFLINE_D1_UNAVAILABLE",true);
  try {
    const identity=await verifyInternalHmacRequest(request,{
      DB:env.DB as unknown as InternalHmacEnv["DB"],
      INTERNAL_HMAC_SECRET:env.INTERNAL_HMAC_SECRET,
      INTERNAL_HMAC_PREVIOUS_SECRET:env.INTERNAL_HMAC_PREVIOUS_SECRET});
    if(identity.body.byteLength>4096) return json(413,"INVALID_REQUEST_SIZE");
    let value:unknown; try {value=JSON.parse(new TextDecoder("utf-8",{fatal:true}).decode(identity.body));}
    catch {return json(400,"INVALID_DEVICE_KEY");}
    if(!value||typeof value!=="object"||Array.isArray(value)) return json(400,"INVALID_DEVICE_KEY");
    const body=value as Record<string,unknown>;
    if(Object.keys(body).some(k=>!["license_id","device_hash","public_key_hex"].includes(k))||
      typeof body.license_id!=="string"||typeof body.device_hash!=="string"||typeof body.public_key_hex!=="string")
      return json(400,"INVALID_DEVICE_KEY");
    await registerOfflineDeviceKeyFromTrustedService(asOfflineDb(env),{
      licenseId:body.license_id,deviceHash:body.device_hash,publicKeyHex:body.public_key_hex});
    return json(200,"DEVICE_KEY_REGISTERED",false,{accepted:true,status:"DEVICE_KEY_REGISTERED"});
  } catch(error) {
    if(error instanceof InternalHmacError) return json(error.status,error.code,error.status>=500);
    if(error instanceof OfflineStoreError) return json(error.status,error.code,error.retryable);
    return json(500,"INTERNAL",true);
  }
}
