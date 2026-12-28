# Virtual staging outreach

Finds listings with empty rooms, finds the listing agent, stages one room, and prepares a private before/after to send. Nothing goes out until you press send on it.

## Start

    ./app.sh

- Operator app: http://localhost:4747
- Landing page: http://localhost:4747/site

It runs only on this computer. `.env` needs `OR_API_KEY`.

## Daily loop

1. **Run > Run everything** finds listings, looks up agents, checks photos and stages up to 12, one per agent.
2. **Start reviewing** opens one photo at a time, full size. Keys: `A` approve, `R` reject, `F` different furniture, `P` another photo, `B` hold for the original, `U` undo, arrows to move, `+` `-` `0` to zoom.
3. **Start sending** goes through approved packets: it checks the listing is still for sale, then `S` twice emails it from your own mailbox and logs it. For texts, or without a mailbox, copy the message (`C`), open the image folder (`O`), send it, and log it.
4. **Follow-ups** come due after three days, at most two per lead.
5. After a yes: stage more rooms, prepare full-size files, record the amount.

A packet can only be logged as sent with a sender name and mailing address, a verified contact, and a listing seen active in the last 48 hours. **Recheck active listings** refreshes that.

## Sending email

Open the sender button at the top right and connect a mailbox. Gmail needs 2-Step Verification and an [app password](https://myaccount.google.com/apppasswords). The login is saved in `.mail.json` on this computer and ignored by git. `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS` and `SMTP_FROM` in `.env` work too.

The app sends one email at a time, at most 20 in 24 hours (`MAIL_DAILY_CAP`). Replies arrive in your inbox, and you log them on the lead.

`send.py` is different: it emails every ready packet in one run, up to `SEND_MAX_PER_RUN`. Use `--dry-run` or `--ids` with it.

## Staging and the check

Before each edit, the fixed parts of the room are listed (windows, doors, stairs, built-ins). The list goes into the edit instruction, and the finished render is checked against it. A failed check gets one retry that names the problem, then waits for you. Nothing is approved automatically, and the check can miss things, so compare every photo.

Furniture comes from the looks in `looks.py`, picked by price tier, light and what recent listings used. Art is only hung where a bare wall was confirmed.

`check.py --ids 2,6` checks finished renders again. `bakeoff.py` compares image models on your own rooms. December 2026, 7 rooms, one render each, judged by eye:

| Model | House intact | Per render | Per accepted render |
|---|---|---|---|
| google/gemini-nano-banana-3 (default) | 6 of 7 | $0.067 | $0.078 |
| meta/muse-image-2 | 5 of 7 | $0.010 | $0.014 |
| openai/gpt-image-2.6-sunburst | 3 of 7 | $0.049 | $0.115 |
| black-forest-labs/flux-3-1-image (fallback) | 1 of 7 | $0.045 | $0.315 |

The check adds about 3 cents a render.

## Command line

`run.sh` runs the pipeline. Each step also runs alone: `harvest.py`, `contacts.py`, `vision.py`, `stage.py`, `review.py`. `outreach.py --help` covers everything after that. Both use the same database as the app.

## Settings (`.env`)

| Name | Default | |
|---|---|---|
| `OR_RUN_BUDGET` | 3 | Dollars per run |
| `OR_SPEND_CAP` | 10 | Dollars per rolling 24 hours |
| `STAGE_MODEL`, `STAGE_FALLBACK` | Nano Banana 3, FLUX 3.1 | The fallback is used only when the first does not answer |
| `MIN_PRICE`, `MAX_PRICE` | 250000, 900000 | Listing price range |
| `PRICE_IMAGE`, `PRICE_PACKAGE`, `PACKAGE_IMAGES` | 25, 99, 5 | Offer used in messages |

## Publishing the landing page

Put `VITE_CONTACT_EMAIL=you@yourdomain.com` in `web/.env`, set the name in `web/src/site/config.ts` and `web/site/index.html`, then run `npm run build:site` in `web`. Upload `web/dist-site`. Never upload `web/dist`, `out` or the database. Prices are written in `web/site/index.html`.

The local page previews before/afters from approved packets. The public build only includes ones where you recorded permission, under **Show it on the website** on a lead that has replied. With none, it shows the drawn room.

## Tests

    .venv/bin/python -m unittest
