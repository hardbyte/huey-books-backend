# Reading Passport

A chatflow where readers tick off a Huey booklist, are congratulated at 5, 10 and
20 books, and get suggestions from the books they haven't read. The first one
follows the "Starting Year 7" list.

## Progress without accounts

Progress is kept in `reading_passports` and `reading_passport_stamps`, not in the
chat session, so it outlives the session. A reader reopens a passport with its
code, for example `brave-otter-4827`, or with a link carrying `?code=`.

The code is the only credential. Anyone holding it can see and change the ticks,
and a determined caller could guess codes, so a passport must never store a name,
an email address or anything else that identifies a child. It records the booklist,
the library whose link the reader used, and which books are ticked.

## How the pieces fit

- `scripts/fixtures/year7-reading-passport-flow.json` holds the wording and routing.
- The flow calls `/v1/reading-passport/{open,create,stamp,unstamp,suggest}`. These
  are internal chat handlers in `app/services/internal_api_handlers.py`, not HTTP
  routes. The rules live in `app/services/reading_passport.py`.
- Questions use `options_source` to offer the unread or read books, and the
  `reading_passport` message type draws the passport card.
- The list is found by slug (`starting-year-7`). It can stay private: the chat reads
  it on the server. Adding or removing books changes every open passport's total.

Suggestions use hues. A book is only described as similar to a liked book when they
share one; otherwise the chat offers the next books on the list. Only books labelled
good to recommend are suggested, and books the reader's library holds come first
among equal matches.

## Deploying the flow

1. Release the API.
2. Give the booklist its slug, then create or update the flow:

   ```sh
   uv run python scripts/deploy_huey_flow.py --api "$API" --token "$TOKEN" \
     --standalone year7-reading-passport-flow.json
   ```

3. Release the student site with that flow's id in `NEXT_PUBLIC_PASSPORT_FLOW_ID`.

The student site opens it at `/passport/`, optionally with `?library=<uuid>`.
