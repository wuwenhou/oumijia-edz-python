import type { CatalogD1Database,D1Statement } from "./catalog/repository";
import { handleDeviceKeySyncRequest,handleOfflineDownloadRequest,type OfflineLeaseHttpEnv } from "./offline-lease/http";
import { handleDeviceKeyEventsRequest } from "./device-keys/http";
import { handleCustomerActivationRequest, type CustomerActivationEnv } from "./auth/activation";
import { createAuthenticatedSnapshotRouteCandidate } from "./snapshot/authenticated-route-candidate";
import { createD1SnapshotResolverSourceCandidate } from "./snapshot/d1-resolver-source-candidate";
import { createSnapshotShardPresignedUrl, type SnapshotR2SigningEnv } from "./storage/r2";
import {
 createDownloadLifecycleDependencies,
 handleDownloadLifecycleCandidate,
 type DownloadLifecycleEnv,
} from "./downloads/lifecycle";
interface D1PreparedStatement extends D1Statement {first<T=Record<string,unknown>>():Promise<T|null>;}
interface D1Database extends CatalogD1Database {prepare(query:string):D1PreparedStatement;}
interface Env extends OfflineLeaseHttpEnv, DownloadLifecycleEnv, CustomerActivationEnv, SnapshotR2SigningEnv {
 APP_ENV?:string; ALLOWED_ORIGIN?:string; DB?:D1Database;
 EDZ_BUCKET?:OfflineLeaseHttpEnv["EDZ_BUCKET"]; INTERNAL_HMAC_KEYS_JSON?:string;
 OFFLINE_LEASE_LOCAL_ENABLED?:string; CUSTOMER_DOWNLOADS_LOCAL_ENABLED?:string;
 CUSTOMER_SESSION_LOCAL_ENABLED?:string; CUSTOMER_CATALOG_SNAPSHOT_LOCAL_ENABLED?:string;
 SNAPSHOT_WATERMARK_HMAC_SECRET?:string;
}
type ApiError={code:string;message:string;retryable:boolean;details:Record<string,unknown>|null};
function responseHeaders(requestId:string,origin:string|null,env:Env):Headers {
 const headers=new Headers({"content-type":"application/json; charset=utf-8","cache-control":"no-store",
  "x-content-type-options":"nosniff","referrer-policy":"no-referrer","x-request-id":requestId,vary:"Origin"});
 if(origin&&env.ALLOWED_ORIGIN&&origin===env.ALLOWED_ORIGIN) {
  headers.set("access-control-allow-origin",origin);
  headers.set("access-control-allow-methods","GET, HEAD, POST, DELETE, OPTIONS");
  headers.set("access-control-allow-headers","Content-Type, X-OUMIJIA-Catalog-Client-Version, Idempotency-Key, Authorization, X-OUMIJIA-Offline-Lease, X-OUMIJIA-Device-Proof, X-OUMIJIA-Device-Nonce, X-OUMIJIA-Device-Timestamp, X-OUMIJIA-Timestamp, X-OUMIJIA-Nonce, X-OUMIJIA-Signature, X-OUMIJIA-Kid");
  headers.set("access-control-max-age","600");
 }
 return headers;
}
function jsonResponse(request:Request,env:Env,status:number,data:unknown,error:ApiError|null=null):Response {
 const id=crypto.randomUUID();const headers=responseHeaders(id,request.headers.get("origin"),env);
 return new Response(request.method==="HEAD"?null:JSON.stringify({api_version:1,request_id:id,data,error}),{status,headers});
}
function errorResponse(request:Request,env:Env,status:number,code:string,message:string,retryable=false,details:Record<string,unknown>|null=null):Response {
 return jsonResponse(request,env,status,null,{code,message,retryable,details});
}
function parseSessionSigningKeyRing(raw:string|undefined):Record<string,string> {
 if(!raw||raw.length>16384) throw new Error("SESSION_KEYS_NOT_CONFIGURED");
 let value:unknown;
 try { value=JSON.parse(raw); } catch { throw new Error("SESSION_KEYS_INVALID"); }
 if(!value||typeof value!=="object"||Array.isArray(value)) throw new Error("SESSION_KEYS_INVALID");
 const entries=Object.entries(value as Record<string,unknown>);
 if(entries.length<1||entries.length>64) throw new Error("SESSION_KEYS_INVALID");
 const keys:Record<string,string>=Object.create(null) as Record<string,string>;
 for(const [kid,secret] of entries) {
  if(!/^[A-Za-z0-9_-]{1,64}$/.test(kid)||typeof secret!=="string"||new TextEncoder().encode(secret).length<32)
   throw new Error("SESSION_KEYS_INVALID");
  keys[kid]=secret;
 }
 return keys;
}

async function handleCatalogSnapshotRequest(request:Request,env:Env):Promise<Response> {
 if(env.APP_ENV!=="local"||env.CUSTOMER_CATALOG_SNAPSHOT_LOCAL_ENABLED!=="true")
  return errorResponse(request,env,503,"CANDIDATE_ROUTE_DISABLED","Customer snapshot routes are local-only candidates and are disabled by default.",false);
 try {
  if(!env.DB||!env.SESSION_SIGNING_KEYS_JSON||!env.SNAPSHOT_WATERMARK_HMAC_SECRET||
     new TextEncoder().encode(env.SNAPSHOT_WATERMARK_HMAC_SECRET).length<32||
     env.R2_NONPROD_SIGNING_ENABLED!=="true"||!env.R2_BUCKET_NAME||
     env.R2_NONPROD_BUCKET_CONFIRMATION!==env.R2_BUCKET_NAME||
     !/(?:^|[-_])(local|dev|staging|sandbox|nonprod)(?:[-_]|$)/i.test(env.R2_BUCKET_NAME)||
     !env.R2_ACCOUNT_ID||!env.R2_ACCESS_KEY_ID||!env.R2_SECRET_ACCESS_KEY)
   throw new Error("SNAPSHOT_DEPENDENCIES_NOT_CONFIGURED");

  const keyRing=parseSessionSigningKeyRing(env.SESSION_SIGNING_KEYS_JSON);
  const watermarkKey=await crypto.subtle.importKey(
   "raw",new TextEncoder().encode(env.SNAPSHOT_WATERMARK_HMAC_SECRET),
   {name:"HMAC",hash:"SHA-256"},false,["sign","verify"]
  );
  const registry=createD1SnapshotResolverSourceCandidate({db:env.DB,watermarkKey});
  const candidateHandler=createAuthenticatedSnapshotRouteCandidate({
   resolveKey:(kid)=>keyRing[kid]??null,
   nowSeconds:()=>Math.floor(Date.now()/1000),
   registry,
   allowedStorageHosts:[env.R2_ACCOUNT_ID+".r2.cloudflarestorage.com"],
   signer:async(objectKey,expiresInSeconds)=>{
    const signed=await createSnapshotShardPresignedUrl(env,objectKey,expiresInSeconds);
    return {url:signed.url,url_expires_at:signed.expires_at,required_headers:signed.required_headers};
   }
  });
  const candidate=await candidateHandler(request);
  if(!candidate) return errorResponse(request,env,404,"NOT_FOUND","Snapshot route not found.");
  const headers=new Headers(candidate.headers);
  const cors=responseHeaders(candidate.headers.get("x-request-id")??crypto.randomUUID(),request.headers.get("origin"),env);
  cors.forEach((value,key)=>{if(key.startsWith("access-control-")) headers.set(key,value);});
  return new Response(candidate.body,{status:candidate.status,statusText:candidate.statusText,headers});
 } catch {
  return errorResponse(request,env,503,"SNAPSHOT_DEPENDENCIES_UNAVAILABLE","The local snapshot route dependencies are unavailable or invalid.",true);
 }
}

async function handleReady(request:Request,env:Env):Promise<Response> {
 if(!env.DB) return errorResponse(request,env,503,"DEPENDENCY_UNAVAILABLE","The catalogue database binding is not configured.",true);
 try {
  const result=await env.DB.prepare("SELECT 1 AS ok").first<{ok:number}>();
  if(!result||result.ok!==1) throw new Error("Unexpected D1 readiness result.");
  return jsonResponse(request,env,200,{status:"ready",dependencies:{d1:"ready"}});
 } catch {return errorResponse(request,env,503,"DEPENDENCY_UNAVAILABLE","The catalogue database is not ready.",true);}
}
function handleOptions(request:Request,env:Env):Response {
 const origin=request.headers.get("origin");
 if(!origin||!env.ALLOWED_ORIGIN||origin!==env.ALLOWED_ORIGIN) return errorResponse(request,env,403,"FORBIDDEN","This origin is not allowed.");
 return new Response(null,{status:204,headers:responseHeaders(crypto.randomUUID(),origin,env)});
}
async function handleRequest(request:Request,env:Env):Promise<Response> {
 const url=new URL(request.url);const path=url.pathname.replace(/\/+$/,"")||"/";
 if(request.method==="OPTIONS") return handleOptions(request,env);
 if(path==="/healthz"&&(request.method==="GET"||request.method==="HEAD"))
  return jsonResponse(request,env,200,{status:"ok",service:"oumijia-edz-edge-api",environment:env.APP_ENV??"unknown"});
 if(path==="/readyz"&&(request.method==="GET"||request.method==="HEAD")) return handleReady(request,env);
 if(path==="/internal/v1/device-keys/events") return handleDeviceKeyEventsRequest(request,env);
 if(path==="/internal/v1/offline-lease/device-keys") return handleDeviceKeySyncRequest(request,env);
 if(path==="/api/v1/session/activate") {
  if(env.APP_ENV!=="local"||env.CUSTOMER_SESSION_LOCAL_ENABLED!=="true")
   return errorResponse(request,env,503,"CANDIDATE_ROUTE_DISABLED","Customer session activation is a local-only candidate and is disabled by default.",false);
  const candidate=await handleCustomerActivationRequest(request,env);
  const headers=new Headers(candidate.headers);
  const cors=responseHeaders(candidate.headers.get("x-request-id")??crypto.randomUUID(),request.headers.get("origin"),env);
  cors.forEach((value,key) => {
   if(key.startsWith("access-control-")) headers.set(key,value);
  });
  return new Response(candidate.body,{status:candidate.status,statusText:candidate.statusText,headers});
 }
 if(path==="/api/v1/offline/download") {
  if(env.APP_ENV!=="local"||env.OFFLINE_LEASE_LOCAL_ENABLED!=="true")
   return errorResponse(request,env,503,"CANDIDATE_ROUTE_DISABLED","The Offline Lease stream-proxy experiment is local-only and disabled by default.",false);
  return handleOfflineDownloadRequest(request,env);
 }
 if(path==="/api/v1/downloads"||path.startsWith("/api/v1/downloads/")) {
  if(env.APP_ENV!=="local"||env.CUSTOMER_DOWNLOADS_LOCAL_ENABLED!=="true")
   return errorResponse(request,env,503,"CANDIDATE_ROUTE_DISABLED","Customer download lifecycle is a local-only candidate and is disabled by default.",false);
  try {
   const deps=createDownloadLifecycleDependencies(env);
   const candidate=await handleDownloadLifecycleCandidate(request,deps);
   const headers=new Headers(candidate.headers);
   const cors=responseHeaders(candidate.headers.get("x-request-id")??crypto.randomUUID(),request.headers.get("origin"),env);
   cors.forEach((value,key) => {
    if(key.startsWith("access-control-")) headers.set(key,value);
   });
   return new Response(candidate.body,{status:candidate.status,statusText:candidate.statusText,headers});
  } catch {
   return errorResponse(request,env,503,"DOWNLOAD_DEPENDENCIES_UNAVAILABLE","The local download candidate dependencies are unavailable.",true);
  }
 }
 if(path==="/api/v1/catalog/snapshot/latest"||path.startsWith("/api/v1/catalog/snapshot/shards/"))
  return handleCatalogSnapshotRequest(request,env);
 if(request.method!=="GET"&&request.method!=="HEAD")
  return errorResponse(request,env,405,"METHOD_NOT_ALLOWED","This endpoint does not support the requested method.");
 if(path==="/api/v1/catalog"||path.startsWith("/api/v1/catalog/"))
  return errorResponse(request,env,503,"SESSION_AUTH_NOT_CONFIGURED","The customer catalogue session contract is not enabled in this build.",true);
 if(path.startsWith("/api/v1")) return errorResponse(request,env,404,"NOT_FOUND","Route not found.");
 return errorResponse(request,env,404,"NOT_FOUND","Route not found.");
}
export default {async fetch(request:Request,env:Env):Promise<Response>{
 try{return await handleRequest(request,env);}
 catch{return errorResponse(request,env,500,"INTERNAL","An unexpected internal error occurred.",true);}
}};
