# Credit limit model monitoring

The monitoring path for the credit limit model. It is a loop, not a line: what
the daily drift job measures ends up changing the model the scoring service
serves, and the reference distributions the next run compares against.

## Components

- **Scoring service** — serves credit limit decisions. For every request it
  writes the request features and the score it returned into the prediction
  log. It loads the model it serves from the model registry, taking whichever
  version currently carries the production alias.
- **Prediction log** — a partitioned Parquet dataset in S3, one file per hour.
- **Repayment outcomes table** — a warehouse table maintained by the collections
  team, holding the realised repayment outcome per account once it is known.
- **Reference distribution store** — a small table of the feature distributions
  the current production model was trained on.
- **Daily drift job** — the centre of the loop. It reads yesterday's predictions
  from the prediction log, reads the reference distributions from the reference
  distribution store, and reads the realised repayment outcomes from the
  outcomes table. From those three it computes population stability indices per
  feature and a realised accuracy figure, and writes them to the drift metrics
  table.
- **Drift metrics table** — a warehouse table, one row per feature per day. Two
  systems read it: PagerDuty is sent a threshold breach whenever a PSI crosses
  0.25, and the retraining trigger reads it looking for sustained drift.
- **PagerDuty** — third-party alerting, not run by us.
- **Retraining trigger** — a scheduled service. When it sees drift sustained
  over three consecutive days it issues a retraining request to the retraining
  job.
- **Retraining job** — fits a new model on a fresh window. It writes the
  candidate model to the model registry, and it writes the refreshed reference
  distributions for that model into the reference distribution store.
- **Model registry** — MLflow. The promoted model version is what the scoring
  service picks up, which closes the loop.
