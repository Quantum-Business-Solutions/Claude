# GoodSuite weekly report refresh

`refresh_report.py` rebuilds the calling numbers on GoodSuite's Weekly Executive Report
(Client Command portal page `goodsuite-weekly-executive-report`). It uses no AI: numbers come from
GoodSuite's HubSpot call records, sentences are templates. Standard library Python only.

Refreshed: header and footer stamps, the three call tiles, the update box, call trend charts,
targets, the Calling table, callers, the pulled-times row and the page-updates log.
Not refreshed: deals, pipeline, meetings, lease list, what prospects said.

It aborts without publishing if the page no longer has the sections it expects, if the result
changes size by more than 20 percent, or if tags are unbalanced. Visibility is read from the page and
passed back unchanged.

    CLIENTCOMMAND_URL=... python3 refresh_report.py --dry-run --out report.html   # build only
    CLIENTCOMMAND_URL=... python3 refresh_report.py                                # publish

Schedule: `.github/workflows/goodsuite-weekly-report.yml` (weekdays, three times a day).
Setup: add the repository secret `CLIENTCOMMAND_URL`, and the workflow file must be on the default branch.
