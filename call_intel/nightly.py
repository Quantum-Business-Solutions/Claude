"""Nightly transcript sync: pulls ConnectAndSell conversations for the last N days (default 14) and writes any transcript that
HubSpot's call record does not have yet. Safe to re-run: calls that already have a transcript are skipped, so late-arriving
transcripts are picked up on a later night. Does NOT score calls (weekly.py does that).

    python3 nightly.py              # dry run
    python3 nightly.py --apply      # write transcripts
    python3 nightly.py --days 30 --apply
Prints a line starting with SUMMARY (JSON) at the end.
"""
import argparse, datetime, json, sys, time
import cas_sync

ap = argparse.ArgumentParser()
ap.add_argument('--days', type=int, default=14)
ap.add_argument('--chunk', type=int, default=7, help='days per ConnectAndSell request window')
ap.add_argument('--apply', action='store_true')
a = ap.parse_args()

today = datetime.date.today()
start = today - datetime.timedelta(days=a.days)
tot = {'conversations_with_transcript': 0, 'written': 0, 'unmatched': 0}
failed, windows = [], 0
d = start
while d <= today:
    e = min(d + datetime.timedelta(days=a.chunk - 1), today)
    for attempt in range(3):
        try:
            st, _ = cas_sync.sync(d, e, apply=a.apply)
            for k in tot: tot[k] += st[k]
            windows += 1
            print('window', d, e, st, flush=True)
            break
        except Exception as ex:
            print('window', d, e, 'attempt', attempt + 1, 'failed:', str(ex)[:200], flush=True)
            time.sleep(20 * (attempt + 1))
    else:
        failed.append('%s..%s' % (d, e))
    d = e + datetime.timedelta(days=1)

summary = {'from': str(start), 'to': str(today), 'apply': a.apply, 'windows_ok': windows, 'windows_failed': failed, **tot}
print('SUMMARY', json.dumps(summary), flush=True)
sys.exit(1 if failed else 0)
