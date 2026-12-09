#!/usr/bin/env python3
"""E-rate buying-window signals for any state, from USAC's free public data. No API key, no AI.

  python3 erate_signal.py --state CT --years 2023 2024 2025 2026 --out out/ct

Produces:
  frn_<state>.csv           every funding request (applicant, service, vendor, contract end, cost, contact)
  windows_recurring.csv     recurring services (internet, managed WiFi, maintenance) whose stated contract ends within --months
  windows_equipment.csv     equipment projects (internal connections); end date = delivery deadline, NOT a re-bid date
  vendors.csv               vendor map: requests, applicants, dollars (competitor map)
  open_bids_<year>.csv      open FCC Form 470 bid notices for the next funding year, earliest award date, bid documents, consultant
Rules: state master contracts are excluded from windows; stated dates stay 'stated'; nothing estimated is put in a due date.
Datasets: qdmp-ygft (Form 471 FRN status), jt8s-3q52 (Form 470 tool data), 39tn-hjzv (Form 470 services requested).
"""
import argparse, csv, collections, datetime as dt, json, os, re, time, urllib.parse, urllib.request

B = "https://opendata.usac.org/resource/"
def get(ds, where, select=None, limit=5000):
    rows, off = [], 0
    while True:
        p = {"$where": where, "$limit": str(limit), "$offset": str(off), "$order": ":id"}
        if select: p["$select"] = select
        with urllib.request.urlopen(B + ds + ".json?" + urllib.parse.urlencode(p), timeout=120) as r: d = json.load(r)
        rows += d
        if len(d) < limit: return rows
        off += limit; time.sleep(1)
def wcsv(path, rows, fields=None):
    if not rows: open(path, "w").write(""); return
    fields = fields or list(rows[0].keys())
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore"); w.writeheader(); w.writerows(rows)
def day(s):
    try: return dt.date.fromisoformat(s[:10]) if s else None
    except Exception: return None

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--state", required=True); ap.add_argument("--years", nargs="+", default=["2024", "2025", "2026"])
    ap.add_argument("--months", type=int, default=24); ap.add_argument("--next-year", default=None, help="funding year of open Form 470s (default: max --years + 1)")
    ap.add_argument("--out", required=True); a = ap.parse_args(); os.makedirs(a.out, exist_ok=True)
    st = a.state.upper(); today = dt.date.today(); nxt = a.next_year or str(int(max(a.years)) + 1)
    frn = get("qdmp-ygft", f"state='{st}' AND funding_year in ({','.join(repr(y) for y in a.years)})")
    wcsv(f"{a.out}/frn_{st}.csv", frn)
    g = collections.defaultdict(list)
    for r in frn: g[(r["ben"], r.get("spin_name", ""), r.get("form_471_service_type_name", ""))].append(r)
    rec, eq = [], []
    for (ben, spin, svc), rs in g.items():
        rs.sort(key=lambda r: r["funding_year"]); last = rs[-1]; exp = day(last.get("contract_expiration_date"))
        if not exp or last["funding_year"] not in a.years[-2:]: continue
        m = (exp - today).days / 30.4
        if not (0 <= m <= a.months): continue
        if last.get("is_based_on_state_master_contract") == "Yes" or re.search(r"Dept of Admin|Department of Admin", spin, re.I): continue  # state master contracts are not open to a separate bid
        cost = sum(float(r.get("total_pre_discount_costs") or 0) for r in rs if r["funding_year"] == last["funding_year"])
        row = dict(ben=ben, organization=last["organization_name"], entity_type=last.get("organization_entity_type_name", ""), service_type=svc, vendor=spin,
                   latest_funding_year=last["funding_year"], contract_end_stated=exp.isoformat(), months_to_end=round(m, 1), yearly_cost_pre_discount=round(cost), contact_email=last.get("cnct_email", ""))
        (eq if svc == "Internal Connections" else rec).append(row)
    key = lambda r: (r["months_to_end"], -r["yearly_cost_pre_discount"])
    wcsv(f"{a.out}/windows_recurring.csv", sorted(rec, key=key)); wcsv(f"{a.out}/windows_equipment.csv", sorted(eq, key=key))
    v = collections.defaultdict(lambda: [0, set(), 0.0])
    for r in frn:
        if r["funding_year"] == a.years[-1]:
            x = v[r.get("spin_name", "")]; x[0] += 1; x[1].add(r["ben"]); x[2] += float(r.get("total_pre_discount_costs") or 0)
    wcsv(f"{a.out}/vendors.csv", sorted([dict(vendor=k, requests=x[0], applicants=len(x[1]), dollars=round(x[2])) for k, x in v.items()], key=lambda r: -r["requests"]))
    f470 = get("jt8s-3q52", f"billed_entity_state='{st}' AND funding_year='{nxt}'"); by = collections.OrderedDict()
    for r in f470:
        o = by.setdefault(r["application_number"], dict(application=r["application_number"], organization=r["billed_entity_name"], type=r.get("applicant_type", ""), city=r.get("billed_entity_city", ""),
            earliest_award_date=(r.get("allowable_contract_date") or "")[:10], posted=(r.get("certified_date_time") or "")[:10], bid_form_pdf=(r.get("form_pdf") or {}).get("url", ""),
            bid_documents=set(), services=collections.Counter(), consultant=re.sub(r"[{}]", "", r.get("consulting_firm_data") or "").split("|")[0],
            authorized_title=r.get("authorized_person_title", ""), applicant_email=r.get("billed_entity_email", ""), contact_email=r.get("contact_email", "")))
        if (r.get("rfp_documents") or {}).get("url"): o["bid_documents"].add(r["rfp_documents"]["url"])
        o["services"][r.get("service_type") or r.get("service_category") or ""] += 1
    rows = []
    for o in by.values():
        o["services"] = "; ".join(f"{k} ({n})" for k, n in o["services"].most_common(4) if k); o["bid_documents"] = " ".join(sorted(o["bid_documents"])[:3]); rows.append(o)
    wcsv(f"{a.out}/open_bids_{nxt}.csv", sorted(rows, key=lambda o: o["earliest_award_date"]))
    print(f"{st}: {len(frn)} requests, {len(rec)} recurring windows, {len(eq)} equipment rows, {len(rows)} open bid notices for FY{nxt}")
main()
