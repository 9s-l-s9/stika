# Churn prediction: feature and model flow

One feature pipeline serves two consumers — the weekly training job and the
online scoring API. Keeping those two fed from the same computation is the
whole point of the design, so the split and the rejoin both matter.

## Components

- **App event topic** — a Kafka topic carrying product usage events from the
  mobile and web clients.
- **Feature pipeline** — a Spark Structured Streaming job. It consumes the app
  event topic and computes the account-level features. It has two sinks: it
  writes dated feature rows to the offline feature table, and it writes the
  latest value of each feature to the online feature store.
- **Offline feature table** — a Delta table in the lake, one row per account
  per day. Used for training only.
- **Online feature store** — a Redis keyspace holding the current feature
  vector per account. Used for serving only.
- **Churn label table** — a warehouse table built by the finance team's
  subscription export. It holds the observed churn outcome per account.
- **Weekly training job** — reads training features from the offline feature
  table and joins them against the churn label table, which it also reads. It
  fits the model and pushes the fitted model to the model registry.
- **Model registry** — MLflow. Holds versioned churn models.
- **Churn scoring API** — a FastAPI service. On start-up and on every promotion
  event it pulls the current production model version from the model registry.
  For each request it looks up the account's current features from the online
  feature store and returns a churn probability.

## Notes

Offline and online features are computed by the same code path in the feature
pipeline, which is how we keep training and serving consistent. Promoting a
model version to production is a registry operation performed by the ML
platform team.
