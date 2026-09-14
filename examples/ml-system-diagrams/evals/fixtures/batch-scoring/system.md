# Nightly propensity scoring

This is the batch scoring pipeline behind the "likely to reorder" flag that the
lifecycle marketing team filters on. It runs once a night; nothing here is
online or request-driven.

## Components

- **Orders database** — the checkout team's Postgres instance. It is the system
  of record for orders and accounts. We are read-only guests on a replica.
- **Nightly extract job** — an Airflow task that runs at 01:00 UTC. It copies
  the previous day's order and account rows out of the orders database.
- **Customer feature table** — `analytics.customer_features` in the warehouse.
  The extract job writes the aggregated per-customer rows it has built into
  this table.
- **Model bucket** — an S3 prefix holding the serialised gradient-boosted model
  that the training pipeline (out of scope for this diagram) produced.
- **Batch scoring job** — the second Airflow task, at 02:00 UTC. It reads the
  customer feature table for the run date and loads the current model artifact
  from the model bucket. Those are its only two inputs.
- **Propensity scores table** — `analytics.propensity_scores` in the warehouse.
  The scoring job writes one scored row per customer here.
- **Marketing dashboard** — a Metabase dashboard. The propensity scores table
  is published to it, and marketers segment audiences from what they see.

## Notes

The extract job and the scoring job never talk to each other directly; they are
coupled only through the feature table, which is how we can rerun scoring
without re-extracting. The scoring job has no write access to the orders
database — the warehouse is the only place it writes.
