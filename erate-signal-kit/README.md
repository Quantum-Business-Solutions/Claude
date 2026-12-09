# E-rate signal kit: find who is ready to buy, for any state and any network, phone or IT product

Built for CCi Voice (Connecticut, Dec 2026) from USAC's free public E-rate data. Runs as a plain Python script: no API key, no AI cost.

    python3 erate_signal.py --state CT --years 2023 2024 2025 2026 --out out/ct

Outputs: every funding request, recurring-service windows (internet, managed WiFi, maintenance) ending within 24 months, equipment projects, a vendor map (competitors), and the **open FCC Form 470 bid notices** for the next funding year, with the earliest award date, bid documents and consultant.

## How to read it
- Recurring windows: the contract end is a stated date. Equipment (internal connections) end dates are delivery deadlines for a project already funded, not re-bid dates: label any refresh timing "est.".
- State master contracts (for example Connecticut's Dept of Admin Services) are excluded: not open to a separate bid.
- Open Form 470s are public bid requests. Anything whose earliest award date is still in the future can be bid on now.
- E-rate does not pay for phone service, so it shows the network side only. Phones and managed IT still come from minutes and bills lists, and from tagging which vendors sell what (phones, managed IT, security, cabling).

## Process for a new customer (about a day)
1. Run the script for the customer's state.
2. Tag the top 15 vendors with the customer's product lines. Mark anything not confirmed from the vendor's own site as "est.".
3. Exclude the customer's existing customers (HubSpot) and their own vendor id.
4. Match organizations to HubSpot companies and contacts, then run the ZoomInfo free check on the contacts (see portal-signoff-kit and the zoominfo-validate function).
5. Add the minutes-and-bills reading for towns and school boards (order of attack: the entity's own minutes, newspaper or notice copy, archive copy, archived state audit, payment ledger). Do not defeat bot walls or logins; use archive copies, a person downloading by hand, or a records request.
6. Hand-check 20 rows. Report every organization with a status, including "publishes nothing" and "records request needed".

## Datasets
qdmp-ygft (Form 471 funding requests), jt8s-3q52 (Form 470 tool data), 39tn-hjzv (Form 470 services requested). Browse the rest at opendata.usac.org.
