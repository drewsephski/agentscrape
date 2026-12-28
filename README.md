# Virtual staging outreach

Finds listings with empty rooms, finds the listing agent, stages one room, and prepares a private before/after to send. You send every message yourself.

## Start

    ./app.sh

- Operator app: http://localhost:4747
- Landing page: http://localhost:4747/site

It runs only on this computer. `.env` needs `OR_API_KEY`.

## Daily loop

1. **Run > Run everything** finds listings, looks up agents, checks photos and stages up to 12, one per agent.
2. **Review** each render. Reject anything that changed the house.
3. **Packets**: copy the message, attach `before-after.jpg`, send it, then log it.
4. **Follow-ups** come due after three days, at most two per lead.
5. After a yes: stage more rooms, prepare full-size files, record the amount.

A packet can only be logged as sent with a sender name and mailing address, a verified contact, and a listing seen active in the last 48 hours. **Recheck active listings** refreshes that.

## Command line

`run.sh` runs the pipeline. Each step also runs alone: `harvest.py`, `contacts.py`, `vision.py`, `stage.py`, `review.py`. `outreach.py --help` covers everything after that. Both use the same database as the app.

## Settings (`.env`)

| Name | Default | |
|---|---|---|
| `OR_RUN_BUDGET` | 3 | Dollars per run |
| `OR_SPEND_CAP` | 10 | Dollars per rolling 24 hours |
| `MIN_PRICE`, `MAX_PRICE` | 250000, 900000 | Listing price range |
| `PRICE_IMAGE`, `PRICE_PACKAGE`, `PACKAGE_IMAGES` | 25, 99, 5 | Offer used in messages |

## Publishing the landing page

Put `VITE_CONTACT_EMAIL=you@yourdomain.com` in `web/.env`, set the name in `web/src/site/config.ts` and `web/site/index.html`, then run `npm run build:site` in `web`. Upload `web/dist-site`. Never upload `web/dist`, `out` or the database. Prices are written in `web/site/index.html`.

## Tests

    .venv/bin/python -m unittest
