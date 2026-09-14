# Card fraud scoring and manual review

Most of this runs in our VPC, but two of the systems in the picture are not
ours, and the review step has a person in it. The boundary is worth being
precise about, because the compliance review keeps asking us where card data
crosses it.

## Components

- **Adyen** — our payment service provider. Not run by us. Adyen publishes an
  authorisation event to our transaction topic for every card authorisation
  attempt.
- **Transaction topic** — the Kafka topic those authorisation events land on.
  It is the only route by which authorisation traffic reaches our services.
- **Feature service** — consumes transaction events from the topic and computes
  account-level and merchant-level features for each one. It passes the
  computed features on to the scoring service.
- **Scoring service** — the fraud model behind a gRPC endpoint. It takes the
  features from the feature service and produces a fraud score, and it does
  two things with the result. It returns an approve-or-decline decision to
  Adyen over Adyen's API, and for anything above the review threshold it
  writes a flagged transaction into the review queue.
- **Review queue** — a Postgres table of transactions awaiting manual review.
  Queued cases are handed to the review console.
- **Review console** — an internal web app. It presents the case detail to the
  analyst. It writes the recorded verdict to the decision store, and where the
  verdict is "confirmed fraud" it also raises a customer contact ticket in
  Zendesk.
- **Fraud analyst** — a person on the risk operations team. The analyst reads
  the case in the console and records a fraud verdict there.
- **Decision store** — an append-only Postgres table of analyst verdicts. It is
  our audit record.
- **Zendesk** — third-party support desk, run by the support organisation, not
  by us.
