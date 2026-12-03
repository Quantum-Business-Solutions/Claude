/**
 * cas-transcript-sync: copy ConnectAndSell conversation transcripts onto the matching HubSpot call records.
 * No AI is used: it only reads ConnectAndSell and writes the `cas_transcript` property in HubSpot.
 *
 *   POST { from: 'YYYY-MM-DD', to: 'YYYY-MM-DD', apply?: boolean, portal_id?: string }     staff or backend (the scheduler)
 *     Both days are included. Keep a window to about four days so it finishes inside the function's time limit.
 *     apply defaults to true; apply:false reports what would be written and writes nothing.
 *     portal_id defaults to the Quantum internal portal, which holds the ConnectAndSell login and the Quantum HubSpot token.
 *
 * Safe to run again: a call that already has a transcript is never rewritten, so a transcript that
 * ConnectAndSell finished late is picked up the next night.
 * Mirrors call_intel/cas_sync.py in the Claude repo (same matching rules).
 */
import { createClient } from 'https://esm.sh/@supabase/supabase-js@2.45.0';

// Self-contained on purpose: this function ships on its own (no ../_shared imports), using the same primitives
// the shared helpers use (backend_service_key / is_team_member / get_client_token RPCs).
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
const corsHeaders = {
  'Access-Control-Allow-Origin': '*',
  'Access-Control-Allow-Headers': 'authorization, x-client-info, apikey, content-type',
};

function same(a: string, b: string) {
  if (a.length !== b.length) return false;
  let d = 0;
  for (let i = 0; i < a.length; i++) d |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return d === 0;
}

/** The backend (the scheduler, presenting the service key) or a QBS team member. Everyone else is refused. */
async function allowed(req: Request, admin: any): Promise<boolean> {
  const bearer = (req.headers.get('authorization') ?? '').replace(/^Bearer\s+/i, '').trim();
  if (!bearer) return false;
  const env = Deno.env.get('SUPABASE_SERVICE_ROLE_KEY');
  if (env && same(bearer, env)) return true;
  try {
    const { data } = await admin.rpc('backend_service_key');
    if (typeof data === 'string' && same(bearer, data)) return true;
  } catch { /* fall through */ }
  const { data: { user } } = await admin.auth.getUser(bearer);
  if (!user) return false;
  const { data: isTeam } = await admin.rpc('is_team_member', { p_user_id: user.id });
  return !!isTeam;
}

function masterKey(): string | null {
  for (const n of ['CC_CREDENTIAL_MASTER_KEY', 'CREDENTIAL_MASTER_KEY']) {
    const v = Deno.env.get(n);
    if (v && v.trim() !== '') return v;
  }
  return null;
}

async function hubspotFetch(path: string, token: string, init?: RequestInit): Promise<any> {
  for (let a = 1; a <= 6; a++) {
    const res = await fetch(`https://api.hubapi.com${path}`, {
      ...init, headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json', ...(init?.headers || {}) },
    });
    if (res.status === 429 || res.status === 502 || res.status === 503) {
      const ra = parseInt(res.headers.get('retry-after') || '0', 10);
      await res.text();
      await sleep(ra > 0 ? ra * 1000 : Math.min(2000 * a, 10000));
      continue;
    }
    if (!res.ok) throw new Error(`HubSpot ${res.status} on ${path}: ${(await res.text()).slice(0, 300)}`);
    await sleep(120);
    return res.status === 204 ? null : res.json();
  }
  throw new Error(`HubSpot retries exhausted on ${path}`);
}

const FN = 'cas-transcript-sync';
const DEFAULT_PORTAL = 'fb71910d-f34a-4d96-ab62-42ec68e28118';
const CAS = 'https://api.connectandsell.com';
const TRANSCRIPT_PROP = 'cas_transcript';
const AI_NOTES_PROP = 'cas_ai_call_notes';
const CALL_PROPS = ['hs_timestamp', 'hs_call_duration', 'hs_call_body', 'hs_call_recording_url', TRANSCRIPT_PROP];

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { ...corsHeaders, 'Content-Type': 'application/json' } });

// ---- ConnectAndSell ----
let lastCas = 0;
async function casFetch(token: string | null, method: string, path: string, body?: unknown, form?: URLSearchParams) {
  for (let a = 0; a < 5; a++) {
    const wait = 400 - (Date.now() - lastCas); // CAS allows 3 requests per second
    if (wait > 0) await sleep(wait);
    lastCas = Date.now();
    const res = await fetch(CAS + path, {
      method,
      headers: form
        ? { 'Content-Type': 'application/x-www-form-urlencoded' }
        : { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
      body: form ? form.toString() : body !== undefined ? JSON.stringify(body) : undefined,
    });
    if ([429, 500, 502, 503, 504].includes(res.status)) { await res.text(); await sleep(2000 + a * 3000); continue; }
    if (!res.ok) throw new Error(`ConnectAndSell ${res.status} on ${path}: ${(await res.text()).slice(0, 200)}`);
    return await res.json();
  }
  throw new Error(`ConnectAndSell retries exhausted on ${path}`);
}

async function casLogin(admin: any, portalId: string): Promise<string> {
  const { data: row } = await admin.from('client_credentials').select('config').eq('portal_id', portalId).eq('service', 'connectandsell').maybeSingle();
  const username = row?.config?.username;
  const { data: secret, error } = await admin.rpc('get_client_token', {
    _portal_id: portalId, _service: 'connectandsell',
    _reason: 'Nightly ConnectAndSell transcript sync into HubSpot (read-only on ConnectAndSell)',
    _caller_function: FN, _master_key: masterKey(),
  });
  if (error) throw new Error(`could not read the ConnectAndSell credential: ${error.message}`);
  if (!username || !secret) throw new Error('This portal has no usable ConnectAndSell credential (missing login or secret, or automation is off).');
  let f: Record<string, string> = {};
  try { f = JSON.parse(secret as string); } catch { /* not JSON */ }
  const pick = (...k: string[]) => { for (const x of k) { const v = f[x] ?? f[x.toLowerCase()]; if (v) return String(v); } return ''; };
  const password = pick('password') || (Object.keys(f).length ? '' : String(secret));
  const apiKey = pick('ApiKey', 'apiKey', 'api_key');
  if (!password || !apiKey) {
    throw new Error(`ConnectAndSell credential is not in the expected shape (fields found: ${Object.keys(f).join(', ') || 'none; plain text'})`);
  }
  const form = new URLSearchParams({ grant_type: 'password', username, password, ApiKey: apiKey, SecretKey: pick('SecretKey', 'secretKey', 'secret_key') });
  const j = await casFetch(null, 'POST', '/Authenticate', undefined, form);
  if (!j?.access_token) throw new Error('ConnectAndSell login did not return a token');
  return j.access_token as string;
}

async function casConversations(token: string, from: string, to: string) {
  const users = await casFetch(token, 'GET', '/api/Reports/GetUsers');
  const list = (users?.data ?? users?.Data ?? users) as { Key?: string }[];
  const ids = list.filter((u) => u && u.Key).map((u) => u.Key);
  const out = new Map<string, any>();
  for (let page = 1; ; page++) {
    const r = await casFetch(token, 'POST', '/api/Reports/ConversationHistoryReport', {
      FromDate: from, ToDate: to, UserId: ids, SessionType: 'All', CallType: 'Both', CallReview: 'Both', PageNumber: page, PageSize: 500,
    });
    for (const x of (r?.data ?? [])) out.set(String(x.LeadtransitId), x);
    if (!r?.Paging?.NextPage) break;
  }
  return [...out.values()];
}

// ---- time: ConnectAndSell stamps conversations in the account's local time (America/Los_Angeles) ----
const laFmt = new Intl.DateTimeFormat('en-US', {
  timeZone: 'America/Los_Angeles', hourCycle: 'h23', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit',
});
function laToUtcMs(ts: string): number {
  const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})/.exec(ts);
  if (!m) return NaN;
  const [y, mo, d, h, mi, s] = m.slice(1).map(Number);
  const wall = Date.UTC(y, mo - 1, d, h, mi, s);
  const offsetAt = (utc: number) => {
    const p = Object.fromEntries(laFmt.formatToParts(new Date(utc)).map((x) => [x.type, x.value]));
    return Date.UTC(+p.year, +p.month - 1, +p.day, +p.hour, +p.minute, +p.second) - utc;
  };
  let utc = wall - offsetAt(wall);
  utc = wall - offsetAt(utc);
  return utc;
}

// ---- matching a conversation to a HubSpot call (same order as cas_sync.py) ----
type CallProps = Record<string, string | null>;
function match(conv: any, callIds: string[], propsBy: Map<string, CallProps>): string | null {
  const lid = String(conv.LeadtransitId);
  const talk = Number(conv.TalkTime || 0);
  const t0 = laToUtcMs(conv.ConversationDate);
  let best: { score: [number, number]; id: string } | null = null;
  for (const cid of callIds) {
    const p = propsBy.get(cid);
    if (!p?.hs_timestamp) continue;
    const dm = (Date.parse(p.hs_timestamp) - t0) / 60000;
    const body = p.hs_call_body ?? '';
    let score: [number, number] | null = null;
    if ((p.hs_call_recording_url ?? '').includes(lid)) score = [0, Math.abs(dm)];
    else if (p.hs_call_duration && Math.abs(Number(p.hs_call_duration) / 1000 - talk) <= 3 && Math.abs(dm) <= 180) score = [1, Math.abs(dm)];
    else if (body.startsWith('CAS Call Notes') && dm >= 0 && dm <= talk / 60 + 25) score = [2, dm];
    else if (body.includes('Agent Disposition: Conversation') && dm >= -1 && dm <= 2) score = [3, Math.abs(dm)];
    if (score && (!best || score[0] < best.score[0] || (score[0] === best.score[0] && score[1] < best.score[1]))) best = { score, id: cid };
  }
  return best ? best.id : null;
}

Deno.serve(async (req) => {
  if (req.method === 'OPTIONS') return new Response(null, { headers: corsHeaders });
  const admin = createClient(Deno.env.get('SUPABASE_URL')!, Deno.env.get('SUPABASE_SERVICE_ROLE_KEY')!);
  if (!(await allowed(req, admin))) return json({ error: 'This endpoint is for QBS staff and the backend.' }, 403);

  let body: { from?: string; to?: string; apply?: boolean; portal_id?: string };
  try { body = await req.json(); } catch { return json({ error: 'Send a JSON body.' }, 400); }
  const re = /^\d{4}-\d{2}-\d{2}$/;
  if (!body.from || !body.to || !re.test(body.from) || !re.test(body.to) || body.from > body.to) {
    return json({ error: 'from and to are required as YYYY-MM-DD, and from must not be after to.' }, 400);
  }
  if ((Date.parse(body.to) - Date.parse(body.from)) / 86_400_000 > 7) return json({ error: 'Keep the window to 8 days or less.' }, 400);
  const apply = body.apply !== false;
  const portalId = body.portal_id || DEFAULT_PORTAL;

  try {
    const { data: hsToken, error: hsErr } = await admin.rpc('get_client_token', {
      _portal_id: portalId, _service: 'hubspot', _reason: 'Nightly ConnectAndSell transcript sync: read calls, write transcripts',
      _caller_function: FN, _master_key: masterKey(),
    });
    if (hsErr) throw new Error(`could not read the HubSpot credential: ${hsErr.message}`);
    if (!hsToken) return json({ ok: false, error: 'This portal has no stored HubSpot credential, or automation is switched off for it.' });
    const hs = { token: hsToken as string, source: 'client' };
    const acct = await hubspotFetch('/account-info/v3/details', hs.token).catch(() => null);

    const casToken = await casLogin(admin, portalId);
    const all = await casConversations(casToken, body.from, body.to);
    const convs = all.filter((c) => c.Transcript && !String(c.Transcript).includes('not available') && String(c.Transcript).length >= 40 && c.CrmId);
    for (const c of convs) c.CrmId = String(c.CrmId).replace(/\.0$/, '');

    // contact -> calls, then the calls' properties
    const byContact = new Map<string, string[]>();
    const contactIds = [...new Set(convs.map((c) => c.CrmId as string))];
    for (let i = 0; i < contactIds.length; i += 100) {
      const r = await hubspotFetch('/crm/v4/associations/contacts/calls/batch/read', hs.token, {
        method: 'POST', body: JSON.stringify({ inputs: contactIds.slice(i, i + 100).map((id) => ({ id })) }),
      });
      for (const x of (r?.results ?? []) as any[]) byContact.set(String(x.from.id), (x.to ?? []).map((t: any) => String(t.toObjectId)));
    }
    const callIds = [...new Set([...byContact.values()].flat())];
    const propsBy = new Map<string, CallProps>();
    for (let i = 0; i < callIds.length; i += 100) {
      const r = await hubspotFetch('/crm/v3/objects/calls/batch/read', hs.token, {
        method: 'POST', body: JSON.stringify({ properties: CALL_PROPS, inputs: callIds.slice(i, i + 100).map((id) => ({ id })) }),
      });
      for (const x of (r?.results ?? []) as any[]) propsBy.set(String(x.id), x.properties);
    }

    const claimed = new Set<string>();
    const writes = new Map<string, Record<string, string>>();
    let unmatched = 0;
    for (const c of [...convs].sort((a, b) => String(a.ConversationDate).localeCompare(String(b.ConversationDate)))) {
      const cid = match(c, byContact.get(c.CrmId) ?? [], propsBy);
      if (!cid || claimed.has(cid)) { unmatched++; continue; }
      claimed.add(cid);
      if (propsBy.get(cid)?.[TRANSCRIPT_PROP]) continue; // already there
      const w: Record<string, string> = { [TRANSCRIPT_PROP]: String(c.Transcript).slice(0, 60000), transcript_source: 'connectandsell' };
      if (c.AICallNotes && !String(c.AICallNotes).includes('No AI Call Notes')) w[AI_NOTES_PROP] = String(c.AICallNotes).slice(0, 60000);
      writes.set(cid, w);
    }

    if (apply) {
      const items = [...writes.entries()];
      for (let i = 0; i < items.length; i += 100) {
        await hubspotFetch('/crm/v3/objects/calls/batch/update', hs.token, {
          method: 'POST', body: JSON.stringify({ inputs: items.slice(i, i + 100).map(([id, properties]) => ({ id, properties })) }),
        });
      }
    }
    return json({
      ok: true, apply, from: body.from, to: body.to, hubspot_portal: acct?.portalId ?? null, hubspot_credential: hs.source,
      conversations: all.length, conversations_with_transcript: convs.length, written: writes.size, unmatched,
    });
  } catch (e) {
    console.error(`${FN}:`, (e as Error).message);
    return json({ ok: false, error: (e as Error).message }, 200);
  }
});
