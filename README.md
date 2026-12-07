# Request Triage Board

A generic open-source template for a sales request pipeline. It tracks a job from the first customer or rep request through pricing, quoting, follow-up, order entry, receiving, and delivery, and it always names who has the next step.

This is a sanitized template. Sample jobs are fictional. There is no live customer data, and there are no company, park, or account names from any real business.

## What it does

- **Admin board** at `/` — Kanban, a power table, a job drawer, and an unmatched-inbox for mail that has not been attached to a card.
- **Inside-sales flow board** at `/flow` — six columns: Request, Pricing, Quoted / Follow-up, Order Entered, On Order, Receive / Invoice / Ship. A **HOT** flag pins a card to the top of its column. Cards idle for three business days (or past a need or promise date) sort to the top.
- **Ball in court** — each open job is classified as inside sales, outside sales, vendor, customer, or done, plus a short next action for inside sales (send RFQs, build the quote, chase the vendor, or enter the order). You can lock a court by hand.
- **Read-only inside-sales view** — optional passcode gate. Inside sales can advance a card one step and undo for a short window. Drafts, notes, and new jobs stay on the admin board.
- **Optional collectors** — scripts that can pull mail or messages into the unmatched inbox. They are off unless you configure them. Nothing in this tree sends mail or writes to an ERP.

Dollar amounts appear on a card only when you set a value or the text contains a single explicit currency figure. Otherwise the board shows an em dash. The board never invents a price.

## How it was built with Grok Bot

Peter Stratton designed and iterated this board with Grok Bot: intake from incoming requests, a ball-in-court owner for every open job, a six-column inside-sales flow, and optional mail collectors. Grok Bot was used to plan the workflow, write and revise the app, and add tests. This public template is a generic copy of that work, with fictional sample jobs only.

## Setup

Requirements: Python 3.10+ and Node.js 18+ (for the admin UI build).

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cd frontend && npm install && npm run build && cd ..
REQUESTS_JSON=samples/demo-requests.json .venv/bin/python -m backend
```

Open http://127.0.0.1:8770/

The database is created on first start and seeded from `samples/demo-requests.json` when `REQUESTS_JSON` points there. Copy `.env.example` to `.env` if you want those defaults in the environment. Do not commit a real job export.

Run the tests:

```bash
.venv/bin/pytest -q
```

A second process can serve the read-only inside-sales view:

```bash
PORT=8771 TRIAGE_READONLY=1 TRIAGE_READONLY_PASSCODE='your-local-passcode' \
  .venv/bin/python -m backend.readonly_app
```

- Admin: http://127.0.0.1:8770/
- Admin preview of the flow board: http://127.0.0.1:8770/flow
- Read-only server: http://127.0.0.1:8771/flow

`deploy/install_local.sh` and the unit files in `deploy/` show one way to run it as a local service. They listen on localhost only. If you publish the board, use your own hostname and do not commit passcodes or tokens.

### Environment (names only)

See `.env.example`. Notable knobs:

| Variable | Notes |
| --- | --- |
| `REQUESTS_JSON` | Optional import path. Use `samples/demo-requests.json` for the fictional demo. |
| `TRIAGE_INTERNAL_DOMAINS` | Domains treated as your company, default `example.com`. |
| `TRIAGE_READONLY_EXCLUDE_PATTERNS` | Optional text used to hide accounts from the branch / read-only view. Defaults are empty. |
| `TRIAGE_API_TOKEN` | Optional bearer token for collectors. |
| `TRIAGE_READONLY_PASSCODE` | Optional gate for the read-only server. |

## License

MIT License. Copyright (c) 2026 Peter Stratton. See [LICENSE](LICENSE).
