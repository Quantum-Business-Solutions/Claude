#!/usr/bin/env python3
"""Refresh the calling numbers on GoodSuite's Weekly Executive Report.

No AI is involved: every number is computed from GoodSuite's HubSpot call records,
every sentence is a template. Standard library only.

What it refreshes (everything about calls):
  header and footer stamps, the three call KPI tiles, the update box (bullets, calls by
  week, by day and by caller), the highlights and plays lines about calls, the three call
  trend charts, the targets table, the Calling table, the callers tables, the
  "when each number was pulled" row and the page-updates log.
What it does not touch: deals, pipeline, meetings, lease list, what prospects said.

Environment:
  CLIENTCOMMAND_URL   Client Command MCP URL (contains its token). Never printed.
Usage:
  python3 refresh_report.py --dry-run --out report.html   # build, do not publish
  python3 refresh_report.py                               # build and publish
"""
import argparse, datetime as dt, json, os, re, statistics, sys, time, urllib.request
from collections import Counter, defaultdict
from zoneinfo import ZoneInfo

PORTAL = os.environ.get("GS_PORTAL_ID", "f24e4ed1-6f85-4814-ba60-76de583a6a76")
SLUG = os.environ.get("GS_REPORT_SLUG", "goodsuite-weekly-executive-report")
CT = ZoneInfo("America/Chicago")
UTC = dt.timezone.utc
HISTORY_START = dt.date(2026, 10, 12)  # first Monday shown in the Calling table
SHORT_MS = 20000
TARGETS = {"calls": 1200, "per100": 6.0, "meet": 4, "noout": 10.0}
CALLER_TEAM = "Telemarketing Team"
MIN_CALLER_CALLS = 100  # calls in the last 28 days to be listed as a caller
LOGGED = {"Meeting Scheduled", "Connected with DM - Qualified", "Connected with DM - Not Now",
          "Connected with DM - Callback Scheduled", "Not Decision Maker",
          "Connected with DM - Not Interested", "Not a Fit"}
FALLBACK_LABELS = {  # used only if the dispositions endpoint cannot be read
    "ab5519a8-ded8-4239-b148-645f5f5f0ec3": "Meeting Scheduled",
    "4f719908-a25f-47d1-80c9-0ba95a00bb99": "Connected with DM - Qualified",
    "bfb09df3-e91a-4fe0-bafd-b59b2c9d78f6": "Connected with DM - Not Now",
    "43b39874-8a61-4346-a856-838de0f2b9ba": "Connected with DM - Callback Scheduled",
    "d91f2773-076c-421d-9099-acd0e43939a6": "Not Decision Maker",
    "f69387bc-c2b0-4554-9fcd-8415cb1bb482": "Connected with DM - Not Interested",
    "ce10bb7a-bceb-4a55-973c-64178a460772": "Not a Fit",
    "73a0d17f-1163-4015-bdd5-ec830791da20": "No answer",
    "9a8bd520-c367-40a4-98e3-b251ba6cb793": "Do Not Contact",
}

# ------------------------------------------------------------------ Client Command MCP
class CC:
    def __init__(self):
        self.url = os.environ["CLIENTCOMMAND_URL"]
        self.sid = None
        self.n = 0
        self._rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                 "clientInfo": {"name": "gs-weekly-report", "version": "1"}})

    def _rpc(self, method, params):
        self.n += 1
        body = json.dumps({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params}).encode()
        h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if self.sid:
            h["Mcp-Session-Id"] = self.sid
        for attempt in range(4):
            try:
                r = urllib.request.urlopen(urllib.request.Request(self.url, body, h), timeout=120)
                self.sid = r.headers.get("Mcp-Session-Id") or self.sid
                txt = r.read().decode()
                break
            except Exception as e:  # network or 5xx: retry with backoff, never print the URL
                if attempt == 3:
                    raise RuntimeError("Client Command request failed: %s" % type(e).__name__)
                time.sleep(2 ** attempt)
        for line in txt.splitlines():
            if line.startswith("data:"):
                txt = line[5:].strip()
                break
        return json.loads(txt)

    def tool(self, name, args):
        out = self._rpc("tools/call", {"name": name, "arguments": args})
        if "error" in out:
            raise RuntimeError("%s: %s" % (name, out["error"]))
        res = out["result"]
        text = "".join(c.get("text", "") for c in res.get("content", []))
        if res.get("isError"):
            raise RuntimeError("%s failed: %s" % (name, text[:300]))
        return text

    def hubspot(self, path, method="GET", body=None):
        args = {"portal_id": PORTAL, "path": path, "method": method,
                "reason": "Scheduled refresh of the weekly executive report calling numbers (read-only)"}
        if body is not None:
            args["body"] = body
        out = json.loads(self.tool("call_hubspot_as_client", args))
        if out.get("status") != 200:
            raise RuntimeError("HubSpot %s returned %s" % (path, out.get("status")))
        return out["data"]

# ------------------------------------------------------------------ data pull
def ct_midnight_utc(d):
    return dt.datetime(d.year, d.month, d.day, tzinfo=CT).astimezone(UTC)

def pull_calls(cc, start_date, end_utc):
    """All calls with hs_timestamp in [start, end). Windowed by week to stay under HubSpot's 10,000 cap."""
    rows, seen = [], set()
    d = start_date
    while ct_midnight_utc(d) < end_utc:
        a = ct_midnight_utc(d)
        b = min(ct_midnight_utc(d + dt.timedelta(days=7)), end_utc)
        after = "0"
        while after is not None:
            body = {"filterGroups": [{"filters": [
                        {"propertyName": "hs_timestamp", "operator": "GTE", "value": a.strftime("%Y-%m-%dT%H:%M:%SZ")},
                        {"propertyName": "hs_timestamp", "operator": "LT", "value": b.strftime("%Y-%m-%dT%H:%M:%SZ")}]}],
                    "properties": ["hs_timestamp", "hs_call_duration", "hs_call_disposition", "hubspot_owner_id"],
                    "sorts": [{"propertyName": "hs_timestamp", "direction": "ASCENDING"}],
                    "limit": 200, "after": after}
            data = cc.hubspot("/crm/v3/objects/calls/search", "POST", body)
            for r in data.get("results", []):
                if r["id"] in seen:
                    continue
                seen.add(r["id"])
                p = r["properties"]
                ts = dt.datetime.strptime(p["hs_timestamp"][:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=UTC)
                dur = p.get("hs_call_duration")
                rows.append({"ts": ts, "dur": int(dur) if dur not in (None, "") else None,
                             "disp": p.get("hs_call_disposition") or None,
                             "owner": p.get("hubspot_owner_id") or None})
            nxt = (data.get("paging") or {}).get("next", {}).get("after")
            after = nxt
            time.sleep(0.25)
        d += dt.timedelta(days=7)
    return rows

def load_labels(cc):
    labels = dict(FALLBACK_LABELS)
    try:
        data = cc.hubspot("/calling/v1/dispositions")
        for x in (data if isinstance(data, list) else data.get("results", [])):
            labels[x["id"]] = x["label"]
    except Exception as e:
        print("warning: using built-in disposition labels (%s)" % e, file=sys.stderr)
    return labels

def load_owners(cc):
    owners, after = {}, None
    while True:
        path = "/crm/v3/owners?limit=500" + ("&after=" + after if after else "")
        data = cc.hubspot(path)
        for o in data.get("results", []):
            name = ("%s %s" % (o.get("firstName") or "", o.get("lastName") or "")).strip() or o.get("email") or o["id"]
            teams = [t["name"] for t in (o.get("teams") or [])]
            owners[str(o["id"])] = {"name": name, "teams": teams}
        after = (data.get("paging") or {}).get("next", {}).get("after")
        if not after:
            return owners

# ------------------------------------------------------------------ stats
def monday(d):
    return d - dt.timedelta(days=d.weekday())

def fmt_d(d, year=False):
    return "%s %d%s" % (d.strftime("%b"), d.day, (", %d" % d.year) if year else "")

def build_stats(rows, labels, owners, now_ct):
    today = now_ct.date()
    cur_start = monday(today)
    recent = Counter(r["owner"] for r in rows if r["owner"] and r["ts"].astimezone(CT).date() >= today - dt.timedelta(days=28))
    callers = sorted({v["name"] for k, v in owners.items() if CALLER_TEAM in v["teams"] and recent[k] >= MIN_CALLER_CALLS})
    def who(o):
        n = owners.get(o, {}).get("name") if o else None
        return n if n in callers else "Others"
    weeks = {}  # monday -> stats
    days = defaultdict(lambda: Counter())
    def blank():
        return {"calls": 0, "logged": 0, "meet": 0, "noout": 0, "noout_nolen": 0, "noout_short": 0,
                "short": 0, "noans": 0, "qual": 0, "notnow": 0, "cb": 0, "dnc": 0,
                "by": defaultdict(lambda: Counter()), "unowned_noout": 0}
    for r in rows:
        d = r["ts"].astimezone(CT).date()
        m = monday(d)
        w = weeks.setdefault(m, blank())
        lab = labels.get(r["disp"]) if r["disp"] else None
        g = who(r["owner"])
        w["calls"] += 1
        c = w["by"][g]; c["calls"] += 1
        days[d]["calls"] += 1
        if r["dur"] is not None and r["dur"] < SHORT_MS:
            w["short"] += 1
        if lab in LOGGED:
            w["logged"] += 1; c["logged"] += 1; days[d]["logged"] += 1
        if lab == "Meeting Scheduled":
            w["meet"] += 1; c["meet"] += 1
        if lab == "No answer": w["noans"] += 1
        if lab == "Connected with DM - Qualified": w["qual"] += 1
        if lab == "Connected with DM - Not Now": w["notnow"] += 1
        if lab == "Connected with DM - Callback Scheduled": w["cb"] += 1
        if lab == "Do Not Contact": w["dnc"] += 1
        if r["disp"] is None:
            w["noout"] += 1; c["noout"] += 1
            if r["dur"] is None:
                w["noout_nolen"] += 1; c["noout_nolen"] += 1
            elif r["dur"] < SHORT_MS:
                w["noout_short"] += 1; c["noout_short"] += 1; c["noout_under20"] += 1
            if not r["owner"]:
                w["unowned_noout"] += 1
    full = sorted(m for m in weeks if m < cur_start)
    return {"weeks": weeks, "days": days, "callers": callers, "cur": cur_start, "full": full,
            "total": len(rows), "today": today}

# ------------------------------------------------------------------ html builders
def n(v): return "{:,}".format(v)
def pct(a, b): return int(round(100.0 * a / b)) if b else 0

def spark(vals, color):
    mn, mx = min(vals), max(vals)
    pts = []
    for i, v in enumerate(vals):
        x = 2 + i * (116 / 6)
        y = 14.0 if mx == mn else 25 - (v - mn) / (mx - mn) * 22
        pts.append((round(x, 1), round(y, 1)))
    p = " ".join("%.1f,%.1f" % q for q in pts)
    return ('<svg viewBox="0 0 120 28" class="spark"><polyline points="%s" fill="none" stroke="var(--%s)" stroke-width="2" '
            'stroke-linejoin="round" stroke-linecap="round"/><circle cx="%.1f" cy="%.1f" r="3" fill="var(--%s)"/></svg>'
            % (p, color, pts[-1][0], pts[-1][1], color))

def delta(cur, prev):
    if prev == 0:
        return '<span class="delta flat">no change</span>' if cur == 0 else '<span class="delta up">new</span>'
    ch = int(round(100.0 * (cur - prev) / prev))
    if ch == 0: return '<span class="delta flat">no change</span>'
    return '<span class="delta %s">%s %d%%</span>' % ("up" if ch > 0 else "down", "▲" if ch > 0 else "▼", abs(ch))

def tiles_html(S):
    f7 = S["full"][-7:]
    W = S["weeks"]
    calls = [W[m]["calls"] for m in f7]; logged = [W[m]["logged"] for m in f7]; meet = [W[m]["meet"] for m in f7]
    last, prev = f7[-1], f7[-2]
    end = last + dt.timedelta(days=6)
    def tile(color, label, vals, prevv, lab=""):
        return ('<div class="tile" style="--accent:var(--%s)"><div class="tl">%s</div><div class="tv">%s%s</div>'
                '<div class="ts">%s prior week</div>%s</div>' % (color, label, n(vals[-1]), delta(vals[-1], prevv), n(prevv), spark(vals, color)))
    return ('<div class="tiles">' + tile("blue", "Calls, %s to %d" % (fmt_d(last), end.day) if last.month == end.month else
            "Calls, %s to %s" % (fmt_d(last), fmt_d(end)), calls, calls[-2], "") +
            tile("aqua", "Logged conversations", logged, logged[-2], "") +
            tile("yellow", "Meeting Scheduled calls", meet, meet[-2], ""))

def chart(vals, labels_, color):
    mx = max(vals) or 1
    out = '<svg viewBox="0 0 520 190" class="chart">'
    for i, (v, l) in enumerate(zip(vals, labels_)):
        x = 30.5 + 70 * i; cx = x + 24.5
        hh = max(1.0, round(140.0 * v / mx, 1)) if v > 0 else 1.0
        y = round(162 - hh, 1) if v > 0 else 162.0
        out += ('<rect x="%.1f" y="%.1f" width="49.0" height="%.1f" rx="4" fill="var(--%s)" opacity="1"/>'
                '<text x="%.1f" y="%.1f" text-anchor="middle" class="bv">%s</text>'
                '<text x="%.1f" y="180" text-anchor="middle" class="bl">%s</text>' % (x, y, hh, color, cx, y - 5, n(v), cx, l))
    return out + "</svg>"

def calling_rows(S):
    W = S["weeks"]; out = ""
    for m in sorted(W):
        if m < HISTORY_START: continue
        w = W[m]
        partial = m >= S["cur"]
        other = max(0, w["calls"] - w["logged"] - w["noans"] - w["noout"])
        label = fmt_d(m) + (" (so far)" if partial else "")
        out += ('<tr><td>%s</td><td>%s</td><td>%d</td><td>%d</td><td>%d</td><td>%d</td><td>%d</td><td>%d</td><td>%s</td><td>%d (%d%%)</td>'
                '<td><div class="stack"><div class="seg" title="Conversations: %d" style="flex:%d;background:var(--aqua)"></div>'
                '<div class="seg" title="No answer: %d" style="flex:%d;background:var(--grid)"></div>'
                '<div class="seg" title="No outcome: %d" style="flex:%d;background:var(--orange)"></div>'
                '<div class="seg" title="Other: %d" style="flex:%d;background:var(--blue)"></div></div></td></tr>' % (
                    label, n(w["calls"]), w["logged"], w["meet"], w["qual"], w["notnow"], w["cb"], w["dnc"], n(w["noans"]),
                    w["noout"], pct(w["noout"], w["calls"]), w["logged"], w["logged"], w["noans"], w["noans"],
                    w["noout"], w["noout"], other, other))
    return out

def trend(vals):  # "up 12%" phrase
    return ""

def chg(cur, prev):
    if not prev: return ""
    c = int(round(100.0 * (cur - prev) / prev))
    return "up %d%%" % c if c > 0 else ("down %d%%" % abs(c) if c < 0 else "unchanged")

def build_narrative(S, stamp, pull):
    W = S["weeks"]; f = S["full"]
    fw, pw = f[-1], f[-2]
    A, B, C = W[fw], W[pw], W.get(S["cur"], None)
    cur_calls = C["calls"] if C else 0
    lab = lambda m: "the week of " + fmt_d(m)
    calls2 = A["calls"] + B["calls"]
    short2 = A["short"] + B["short"]; noans2 = A["noans"] + B["noans"]; logged2 = A["logged"] + B["logged"]
    nolen2 = A["noout_nolen"] + B["noout_nolen"]; noout2 = A["noout"] + B["noout"]
    # day pattern in the last full week
    wd = sorted(d for d in S["days"] if monday(d) == fw)
    daycalls = [(d, S["days"][d]["calls"]) for d in wd]
    ref = [S["days"][d]["calls"] for d in S["days"] if monday(d) in (fw, pw) and d.weekday() < 5]
    med = statistics.median(ref) if ref else 0
    low = [(d, c) for d, c in daycalls if med and c < 0.6 * med and d.weekday() < 5]
    # best prior full week for the comparison sentence
    prior_max = max((W[m]["calls"] for m in f[:-2]), default=0)
    bullets = []
    bullets.append("<b>Calls and conversations.</b> %s calls in %s against %s the week before (%s). Logged conversations were %d against %d."
                   % (n(A["calls"]), lab(fw), n(B["calls"]), chg(A["calls"], B["calls"]) or "n/a", A["logged"], B["logged"]))
    bullets.append("<b>Most calls are short no-answers.</b> Of the %s calls in the last two full weeks, %s (%d%%) lasted under 20 seconds and %s (%d%%) were No answer. "
                   "The %d logged conversations are %.1f per 100 calls, against a proposed %d."
                   % (n(calls2), n(short2), pct(short2, calls2), n(noans2), pct(noans2, calls2), logged2, 100.0 * logged2 / max(1, calls2), TARGETS["per100"]))
    bullets.append("<b>Meetings booked on a call:</b> %d in %s, %d in %s and %d so far this week, against a proposed target of %d a week."
                   % (B["meet"], lab(pw), A["meet"], lab(fw), C["meet"] if C else 0, TARGETS["meet"]))
    dtxt = ", ".join(str(c) for d, c in daycalls)
    lowtxt = (" " + "; ".join("%s had %d" % (d.strftime("%a %b ") + str(d.day), c) for d, c in low) + ", under 60%% of a typical day (median %d). Worth asking what happened." % med) if low else ""
    bullets.append("<b>Calls by day.</b> In %s, calls per weekday were %s.%s" % (lab(fw), dtxt, lowtxt))
    cs = []
    for c in S["callers"]:
        a, b = A["by"][c]["calls"], B["by"][c]["calls"]
        cs.append("%s made %s and %s" % (c, n(b), n(a)))
    oth = (B["by"]["Others"]["calls"], A["by"]["Others"]["calls"])
    bullets.append("<b>The callers</b> (%s, then %s). %s. Account executives and dialer records with no owner made %s and %s."
                   % (fmt_d(pw), fmt_d(fw), "; ".join(cs), n(oth[0]), n(oth[1])))
    bullets.append("<b>Outcomes.</b> No outcome is %d%% of calls in %s and %d%% in %s. %s of the %s calls with no outcome in the last two full weeks have no call length recorded rather than being short calls, "
                   "and %s have no owner. %s"
                   % (pct(B["noout"], B["calls"]), lab(pw), pct(A["noout"], A["calls"]), lab(fw), n(nolen2), n(noout2),
                      n(A["unowned_noout"] + B["unowned_noout"]),
                      ("No calls under 20 seconds are missing an outcome." if A["noout_short"] + B["noout_short"] == 0 else
                       "%d calls under 20 seconds are missing an outcome." % (A["noout_short"] + B["noout_short"]))))
    if C:
        bullets.append("<b>This week so far (%s to today):</b> %s calls with %d logged conversations and %d Meeting Scheduled. Outcomes are often added after the call, so treat this week as early."
                       % (fmt_d(S["cur"]), n(C["calls"]), C["logged"], C["meet"]))
    return bullets, (A, B, C, fw, pw, nolen2, noout2, calls2)

def update_box(S, stamp, pull):
    W = S["weeks"]
    bullets, _ = build_narrative(S, stamp, pull)
    f = S["full"]
    weeks_tbl = ""
    for m in sorted(W)[-7:]:
        w = W[m]; partial = m >= S["cur"]
        a = fmt_d(m) + " to " + fmt_d(m + dt.timedelta(days=6)) + (", so far" if partial else "")
        weeks_tbl += "<tr><td>%s</td><td>%s</td><td>%d</td><td>%d</td><td>%d of %s (%d%%)%s</td></tr>" % (
            a, n(w["calls"]), w["logged"], w["meet"], w["noout"], n(w["calls"]), pct(w["noout"], w["calls"]), ", still filling in" if partial else "")
    days_tbl = ""
    for d in sorted(S["days"]):
        if monday(d) < f[-2]: continue
        c = S["days"][d]
        tail = ", so far" if d == S["today"] else ""
        days_tbl += "<tr><td>%s %s %d%s</td><td>%s</td><td>%d</td></tr>" % (d.strftime("%a"), d.strftime("%b"), d.day, tail, n(c["calls"]), c["logged"])
    caller_tbl = ""
    groups = S["callers"] + ["Others"]
    for g in groups:
        gname = g if g != "Others" else "Account executives and records with no owner"
        for m in sorted(W)[-4:]:
            c = W[m]["by"][g]; partial = m >= S["cur"]
            lab = fmt_d(m) + " to " + fmt_d(m + dt.timedelta(days=6)) + (", so far" if partial else "")
            no = c["noout"]
            extra = ""
            if no:
                bits = []
                if c["noout_nolen"]: bits.append("%d with no call length" % c["noout_nolen"])
                if c["noout_under20"]: bits.append("%d under 20 s" % c["noout_under20"])
                extra = " (%s)" % ", ".join(bits) if bits else ""
            caller_tbl += "<tr><td>%s</td><td>%s</td><td>%s</td><td>%d%s</td><td>%d</td></tr>" % (gname, lab, n(c["calls"]), no, extra, c["logged"])
    return ('<section class="card" id="update"><h2>Update, %s: calls through %s</h2><p class="sub">Calls were re-pulled from GoodSuite\'s HubSpot on %s '
            '(%s calls since %s). The call charts and tables on this page are refreshed automatically. Deals, pipeline, meetings, the lease list and what prospects '
            'said were not refreshed and still read as of the dates in the table at the bottom of the page.</p>\n'
            '<ul class="hl">%s</ul>\n'
            '<h3>Calls by week</h3><div class="tw"><table class=""><thead><tr><th>Week</th><th>Calls</th><th>Logged conversations</th><th>Meeting Scheduled calls</th><th>Calls with no outcome</th></thead><tbody>%s</tbody></table></div>\n'
            '<h3>Calls by day</h3><div class="tw"><table class=""><thead><tr><th>Day</th><th>Calls</th><th>Logged conversations</th></thead><tbody>%s</tbody></table></div>\n'
            '<h3>Calls by caller</h3><div class="tw"><table class=""><thead><tr><th>Caller</th><th>Week</th><th>Calls</th><th>No outcome</th><th>Logged conversations</th></thead><tbody>%s</tbody></table></div>\n'
            '<p class="note">A logged conversation is a call with one of these outcomes: Meeting Scheduled, DM Qualified, DM Not Now, Callback Scheduled, Not Decision Maker, Not Interested or Not a Fit. '
            'Records with no owner are call records the dialer creates without a person, and most have no outcome. Calls are counted by Central Time week, Monday to Sunday, and the current week is still in progress. '
            'Calls from Nov 17 on have not been scored by the call analysis, so the what-prospects-said section is unchanged.</p></section>'
            % (fmt_d(S["today"]), pull.split(", ")[-1].replace(" CT", "") + " CT", pull, n(S["total"]), fmt_d(HISTORY_START),
               "".join("<li>%s</li>\n" % b.replace("<b>Calls and conversations.</b>", "<b>Volume and conversations.</b>", 1) for b in bullets), weeks_tbl, days_tbl, caller_tbl))

# ------------------------------------------------------------------ page patching
class Abort(Exception): pass

def sub1(h, pattern, repl, name, flags=re.S):
    m = list(re.finditer(pattern, h, flags))
    if len(m) != 1:
        raise Abort("anchor '%s' matched %d times (expected 1)" % (name, len(m)))
    a, b = m[0].span()
    return h[:a] + repl(m[0]) + h[b:]

def patch_page(h, S, stamp, pull):
    W = S["weeks"]; f = S["full"]; f7 = f[-7:]; fw, pw = f[-1], f[-2]
    A, B = W[fw], W[pw]
    labs7 = [fmt_d(m) for m in f7]
    last4 = f[-4:]
    # header + footer
    wk_end = fw + dt.timedelta(days=6)
    hdr = ("Week ending Sunday, %s · Page updated %s · calls as of %s, other figures as of Dec 1, 2026, call analysis as of Nov 12, 2026"
           % (wk_end.strftime("%B ") + str(wk_end.day) + ", " + str(wk_end.year), stamp, pull))
    h = sub1(h, r"(<h1>Weekly Executive Report</h1><p>)(.*?)(</p></div></header>)", lambda m: m.group(1) + hdr + m.group(3), "header")
    h = sub1(h, r"(<footer class=\"qfoot\">.*?<div>)(Updated .*?)(</div></footer>)",
             lambda m: m.group(1) + "Updated %s · calls as of %s, other figures as of Dec 1, 2026, call analysis as of Nov 12, 2026" % (stamp, pull) + m.group(3), "footer")
    # tiles
    h = sub1(h, r"<div class=\"tiles\">.*?(?=<div class=\"tile\" style=\"--accent:var\(--green\)\">)", lambda m: tiles_html(S), "tiles")
    for old in ("Deals won, 30 days", "Won, 90 days", "Open pipeline"):
        h = h.replace('<div class="tl">%s</div>' % old, '<div class="tl">%s (as of Dec 1)</div>' % old)
    # update box
    h = sub1(h, r"<section class=\"card\" id=\"update\">.*?(?=<section class=\"card\" id=\"highlights\">)", lambda m: update_box(S, stamp, pull), "update box")
    # highlights and plays
    bullets, ctx = build_narrative(S, stamp, pull)
    A_, B_, C_, fw_, pw_, nolen2, noout2, calls2 = ctx
    h = sub1(h, r"<li><b>Calls and conversations\.</b>.*?</li>", lambda m: "<li>%s</li>" % bullets[0], "highlight calls")
    h = sub1(h, r"<li><b>Call outcomes[^<]*</b>.*?</li>", lambda m: "<li><b>Call outcomes.</b> No outcome is %d%% of calls in the week of %s and %d%% in the week of %s. %s of the %s calls with no outcome have no call length recorded, and %d calls under 20 seconds have no outcome.</li>"
             % (pct(B["noout"], B["calls"]), fmt_d(pw), pct(A["noout"], A["calls"]), fmt_d(fw), n(nolen2), n(noout2), A["noout_short"] + B["noout_short"]), "highlight outcomes")
    h = sub1(h, r"<li style=\"border-left-color:var\(--orange\)\"><b>Data freshness\.</b>.*?</li>",
             lambda m: "<li style=\"border-left-color:var(--orange)\"><b>Data freshness.</b> Calls were pulled from HubSpot on %s and refresh automatically. Meetings, lease dates and deals were last pulled on Dec 1, 2026, 1:22 PM CT and have not been refreshed since.</li>" % pull, "freshness")
    h = sub1(h, r"<li><b>Keep outcomes on every call\.</b>.*?</li>",
             lambda m: "<li><b>Keep outcomes on every call.</b> Short calls with no note are getting No answer: %d calls under 20 seconds have no outcome in the last two full weeks. The %s calls with no outcome have no call length recorded and are mostly dialer records with no owner, so check where they come from.</li>"
             % (A["noout_short"] + B["noout_short"], n(nolen2)), "plays")
    h = sub1(h, r"(The Nov 17 check found the right outcome on 96 of 100 calls when the note names one\. )(.*?)(</td>)",
             lambda m: m.group(1) + "On Dec 1 short Apollo calls with no note were set to No answer. In the last two full weeks %d calls under 20 seconds have no outcome, and %s calls have no outcome and no call length, so the check stays open." % (A["noout_short"] + B["noout_short"], n(nolen2)) + m.group(3), "asks")
    # charts
    for title, key, color in (("Calls per week", "calls", "blue"), ("Logged conversations per week", "logged", "aqua"), ("Meeting Scheduled calls per week", "meet", "yellow")):
        vals = [W[m][key] for m in f7]
        h = sub1(h, r"(<h3>%s</h3>)<svg .*?</svg>" % re.escape(title), lambda m: m.group(1) + chart(vals, labs7, color), "chart " + title)
    # targets
    l4 = [W[m] for m in last4]
    avg_calls = sum(w["calls"] for w in l4) / 4.0
    sum_calls = sum(w["calls"] for w in l4)
    per100_avg = 100.0 * sum(w["logged"] for w in l4) / max(1, sum_calls)
    meet_avg = sum(w["meet"] for w in l4) / 4.0
    nooutshare_avg = 100.0 * sum(w["noout"] for w in l4) / max(1, sum_calls)
    chip = lambda ok: '<span class="chip green">On target</span>' if ok else '<span class="chip orange">Below target</span>'
    per100_last = 100.0 * A["logged"] / max(1, A["calls"])
    no_last = 100.0 * A["noout"] / max(1, A["calls"])
    rows = [("Calls per week", "%s" % n(int(round(avg_calls))), n(A["calls"]), n(TARGETS["calls"]), chip(A["calls"] >= TARGETS["calls"])),
            ("Logged conversations per 100 calls", "%.1f" % per100_avg, "%.1f" % per100_last, "%.1f" % TARGETS["per100"], chip(per100_last >= TARGETS["per100"])),
            ("Meeting Scheduled calls per week", "%.1f" % meet_avg, str(A["meet"]), str(TARGETS["meet"]), chip(A["meet"] >= TARGETS["meet"])),
            ("Share of calls with no outcome", "%d%%" % int(round(nooutshare_avg)), "%d%%" % int(round(no_last)), "under %d%%" % TARGETS["noout"], chip(no_last < TARGETS["noout"]))]
    for label, a4, last, tgt, ch in rows:
        h = sub1(h, r"<tr><td>%s</td>.*?</tr>" % re.escape(label), lambda m: "<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (label, a4, last, tgt, ch), "target " + label)
    h = h.replace("<td>Deals won per week, last full week</td>", "<td>Deals won per week, last full week (as of Dec 1)</td>")
    # calling table
    h = sub1(h, r"(<section class=\"card\" id=\"calling\">.*?<tbody>)(.*?)(</tbody>)", lambda m: m.group(1) + calling_rows(S) + m.group(3), "calling table")
    # callers
    cw = sorted(W)[-4:]
    hdr = "".join("<th>%s</th>" % (fmt_d(m) + (" (so far)" if m >= S["cur"] else "")) for m in cw)
    body = ""
    since = sum(1 for _ in W if _ >= HISTORY_START)
    for c in S["callers"]:
        body += "<tr><td>%s</td>%s<td>%d</td></tr>" % (c, "".join("<td>%s</td>" % n(W[m]["by"][c]["calls"]) for m in cw), sum(W[m]["by"][c]["meet"] for m in W if m >= HISTORY_START))
    h = sub1(h, r"(<h3>The two callers, calls per week</h3><div class=\"tw\"><table class=\"\">).*?(</table></div>)",
             lambda m: m.group(1) + "<thead><tr><th>Caller</th>%s<th>Meeting Scheduled calls (%d weeks)</th></thead><tbody>%s</tbody>" % (hdr, since, body) + m.group(2), "two callers")
    last3 = f[-3:]
    tot = {c: sum(W[m]["by"][c]["calls"] for m in last3) for c in S["callers"]}
    mx = max(tot.values()) or 1
    bars = "".join('<div class="hr"><div class="hl">%s</div><div class="ht"><div class="hf" style="width:%.1f%%;background:var(--blue)"></div></div><div class="hv">%s</div><div class="hx"></div></div>' % (c, 100.0 * v / mx, n(v)) for c, v in sorted(tot.items(), key=lambda x: x[1]))
    h = sub1(h, r"<h3>Calls in the last three[^<]*</h3><div class=\"hb\">.*?(?=<details>)",
             lambda m: "<h3>Calls in the last three full weeks (%s to %s)</h3><div class=\"hb\">%s</div>" % (fmt_d(last3[0]), fmt_d(last3[-1] + dt.timedelta(days=6)), bars), "bars")
    # reps callers table
    rb = ""
    for c in S["callers"]:
        t3 = sum(W[m]["by"][c]["calls"] for m in last3)
        meet_all = sum(W[m]["by"][c]["meet"] for m in W if m >= HISTORY_START)
        cut = fw - dt.timedelta(days=7)  # last two full weeks
        sh = sum(W[m]["by"][c]["noout_under20"] for m in (pw, fw))
        oth = sum(W[m]["by"][c]["noout"] for m in (pw, fw)) - sh
        rb += "<tr><td>%s</td><td>%s</td><td>%d</td><td>%d</td><td>%d</td></tr>" % (c, n(t3), meet_all, sh, oth)
    h = sub1(h, r"(<h3>Callers</h3><div class=\"tw\"><table class=\"\">).*?(</table></div>)(<p class=\"note\">).*?(</p>)",
             lambda m: m.group(1) + "<thead><tr><th>Caller</th><th>Calls, last 3 full weeks</th><th>Meeting Scheduled calls, since %s</th><th>No outcome, last 2 full weeks, under 20 s</th><th>No outcome, last 2 full weeks, 20 s or more or no length</th></thead><tbody>%s</tbody>" % (fmt_d(HISTORY_START), rb) + m.group(2) + m.group(3) +
             "Calls under 20 seconds with no outcome are rare because the workflow sets short calls with no note to No answer. Calls with no outcome and no call length recorded are mostly dialer records with no owner; a rep should look at any that belong to a caller. The HubSpot Owner field is empty on almost every Deals (AD) record, so account executive figures use the Owner Name field the Salesforce sync fills." + m.group(4), "reps callers")
    # pulled table + log
    h = sub1(h, r"(<td>Calls by week and by caller</td><td style=\"white-space:nowrap\">)(.*?)(</td>)", lambda m: m.group(1) + pull + m.group(3), "pulled row")
    entry = ('<tr data-auto="1"><td style="white-space:nowrap">%s</td><td>Automatic refresh: re-pulled all calls since %s from HubSpot (%s calls, through %s) and rebuilt the call numbers, charts, targets, Calling table, callers and update box. '
             'Deals, pipeline, meetings, the lease list, the list of logged conversations and what prospects said were not refreshed.</td></tr>' % (stamp, fmt_d(HISTORY_START), n(S["total"]), pull))
    marker = '<h3>Page updates</h3><div class="tw"><table><thead><tr><th>When</th><th>What changed</th></tr></thead><tbody>'
    if h.count(marker) != 1:
        raise Abort("page updates log anchor not found")
    i = h.index(marker) + len(marker)
    if h[i:].startswith('<tr data-auto="1">'):
        j = h.index("</tr>", i) + 5
        h = h[:i] + entry + h[j:]
    else:
        h = h[:i] + entry + h[i:]
    return h

def sanity(old, new):
    must = ['id="update"', 'id="highlights"', 'id="calling"', 'id="trends"', 'id="targets"', 'id="reps"', "</html>", "Page updates"]
    for s in must:
        if s not in new: raise Abort("result is missing %s" % s)
    if not (0.8 * len(old) <= len(new) <= 1.25 * len(old)):
        raise Abort("size changed too much: %d -> %d" % (len(old), len(new)))
    for tag in ("section", "table", "tbody", "svg", "div", "ul"):
        a = len(re.findall("<%s[ >]" % tag, new)); b = len(re.findall("</%s>" % tag, new))
        if a != b: raise Abort("unbalanced <%s>: %d open, %d close" % (tag, a, b))
    if "—" in new.replace(old, ""): raise Abort("em dash in generated text")

# ------------------------------------------------------------------ main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="build the page but do not publish it")
    ap.add_argument("--out", help="write the built html to this file")
    ap.add_argument("--cache", help="json file: reuse pulled calls if present, save them if not (testing)")
    ap.add_argument("--from-file", help="start from this html file instead of the live page (testing)")
    a = ap.parse_args()
    cc = CC()
    now_utc = dt.datetime.now(UTC)
    now_ct = now_utc.astimezone(CT)
    stamp = "%s %d, %d, %s CT" % (now_ct.strftime("%b"), now_ct.day, now_ct.year, now_ct.strftime("%-I:%M %p"))
    labels, owners = load_labels(cc), load_owners(cc)
    if a.cache and os.path.exists(a.cache):
        rows = json.load(open(a.cache))
        for r in rows: r["ts"] = dt.datetime.fromisoformat(r["ts"])
    else:
        rows = pull_calls(cc, HISTORY_START, now_utc)
        if a.cache:
            json.dump([dict(r, ts=r["ts"].isoformat()) for r in rows], open(a.cache, "w"))
    pull = stamp  # the calls were pulled seconds ago
    S = build_stats(rows, labels, owners, now_ct)
    if len(S["full"]) < 8:
        raise Abort("not enough full weeks pulled (%d)" % len(S["full"]))
    doc = json.loads(cc.tool("get_portal_document", {"portal_id": PORTAL, "slug": SLUG}))
    old = open(a.from_file).read() if a.from_file else doc["content"]
    new = patch_page(old, S, stamp, pull)
    sanity(old, new)
    if a.out:
        open(a.out, "w").write(new)
    print("calls pulled: %d | full weeks: %d | page %d -> %d chars" % (len(rows), len(S["full"]), len(old), len(new)))
    for m in S["full"][-4:] + [S["cur"]]:
        w = S["weeks"].get(m)
        if w: print("  %s calls=%d logged=%d meet=%d noout=%d" % (m, w["calls"], w["logged"], w["meet"], w["noout"]))
    if a.dry_run:
        print("dry run: not published"); return
    cc.tool("upsert_portal_document", {"portal_id": PORTAL, "slug": SLUG, "title": doc["title"], "category": doc.get("category") or "Sales",
                                        "visibility": doc["visibility"], "layout": "whole", "content": new})
    print("published %s (visibility unchanged: %s)" % (SLUG, doc["visibility"]))

if __name__ == "__main__":
    try:
        main()
    except Abort as e:
        print("ABORTED, nothing was published: %s" % e, file=sys.stderr); sys.exit(2)
