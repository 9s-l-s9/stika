# Marketplace feed ranking

The ranking system behind the marketplace home feed. It splits into an offline
training plane and an online serving plane.

## Outside both planes

- **Mobile client** — sends a feed request to the feed API and renders the feed
  it receives back. It also emits engagement events to the engagement topic.
- **Engagement topic** — a Kafka topic of taps, saves and purchases.
- **Streaming feature job** — a Flink job. It reads engagement events from the
  engagement topic and writes updated feature values into the online feature
  store.

## Online serving plane

- **Feed API** — receives the feed request, sends the request context to the
  candidate generator, receives the ranked items from the ranking service and
  returns the rendered feed to the mobile client. It also emits served
  impressions onto the engagement topic.
- **Item index** — an Elasticsearch index of listings; it supplies candidate
  items to the candidate generator.
- **Candidate generator** — narrows the listings down and passes the candidate
  set to the ranking service.
- **Online feature store** — Redis. It serves online features to the ranking
  service.
- **Ranking service** — scores the candidate set using the online features and
  the promoted ranker it loads from the model registry, then hands the ranked
  items to the feed API.

## Offline training plane

- **Event lake** — Iceberg tables in S3. Engagement events are archived here
  from the engagement topic. Both the label job and the feature backfill job
  read raw events from it.
- **Label job** — derives engagement labels and writes them to the training set
  table.
- **Training set table** — labelled examples. Read by the ranker training job
  and by the offline evaluation job.
- **Feature backfill job** — recomputes historical feature values and writes
  them into the offline feature store.
- **Offline feature store** — an Iceberg table of point-in-time features; it
  supplies training features to the ranker training job.
- **Ranker training job** — fits the ranker from the training features and the
  training labels, and hands the candidate ranker to the offline evaluation job.
- **Offline evaluation job** — scores the candidate ranker against holdout
  labels from the training set table and writes the approved ranker into the
  registry.
- **Model registry** — MLflow. Holds ranker versions and the production alias.
