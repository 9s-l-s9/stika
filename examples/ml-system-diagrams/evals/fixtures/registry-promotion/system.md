# Inventory demand forecasting

A nightly forecast of units sold per SKU per store. The chain from the
operational database to the served model is short, but each hop has a definite
direction and we have had diagrams get them backwards before.

## Components

- **Inventory database** — the operational Postgres instance behind the
  warehouse-management app. It is the origin of every row in this system.
- **CDC topic** — a Kafka topic. A Debezium connector tails the inventory
  database's write-ahead log and emits a row change event onto this topic for
  every insert, update and delete. Change events therefore leave the inventory
  database and arrive on the topic; nothing on the topic is applied back to the
  operational database.
- **Sink job** — a Flink job that consumes change events from the CDC topic and
  materialises them as hourly inventory snapshots, which it loads into the
  warehouse.
- **Warehouse** — Snowflake. Holds the snapshot tables the sink job loads, and
  is where the published forecasts are stored as well.
- **Nightly training job** — reads the last 90 days of snapshots from the
  warehouse as its training data, fits the forecasting model, and pushes the
  new model version into the model registry. The training job is the only
  writer of the registry.
- **Model registry** — MLflow, backed by Postgres and S3. It holds versioned
  forecast models and the production alias.
- **Forecast service** — a container that pulls the model version currently
  aliased as production out of the registry, runs the nightly forecast, and
  writes the published forecasts into the warehouse. The forecast service is a
  reader of the registry and never writes to it.
