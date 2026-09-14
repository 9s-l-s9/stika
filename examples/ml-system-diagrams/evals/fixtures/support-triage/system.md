# Support ticket triage

The triage classifier predicts which specialist queue an inbound support ticket
belongs to. This describes the system as it stands today, not the version in
the roadmap.

## Components

- **Zendesk** — the support desk, run by the support organisation. New tickets
  originate here, and it is also where the queue assignment ends up.
- **Ingest worker** — a small service subscribed to Zendesk's webhook. It
  receives every new ticket and writes the normalised ticket row into the
  ticket store.
- **Ticket store** — a Postgres table with the ticket body, the requester, the
  assigned queue, and the queue the ticket was finally resolved in. Two things
  read it: the triage classifier reads the ticket text of new rows, and the
  weekly training job reads the historical rows.
- **Triage classifier** — a DistilBERT text classifier behind an HTTP endpoint.
  It reads the ticket text out of the ticket store and emits a predicted
  category to the routing service.
- **Routing service** — applies the team's routing rules to the predicted
  category and writes the resulting queue assignment back into Zendesk. Every
  assignment that reaches Zendesk goes through this service.
- **Corrections table** — a Postgres table. When a ticket is re-categorised by
  hand in Zendesk, a Zendesk webhook writes the before-and-after category into
  this table. It is a busy table: roughly 8% of tickets are re-categorised.
- **Weekly quality report** — a scheduled notebook. It reads the corrections
  table and charts the correction rate per category. This is the only consumer
  of the corrections table.
- **Weekly training job** — runs Sunday night. It builds its training set from
  the ticket store, taking the resolved queue on each historical row as the
  label, and fits a new classifier. It writes the fitted classifier to the
  model bucket.
- **Model bucket** — an S3 prefix. The triage classifier loads its weights from
  here at start-up.
