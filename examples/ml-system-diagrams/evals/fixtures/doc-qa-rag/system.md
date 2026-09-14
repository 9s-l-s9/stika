# Internal policy assistant

A retrieval-augmented question answering service over our HR and finance policy
documents. Answering happens on the request path; ingestion and evaluation are
scheduled jobs.

## Ingestion

- **SharePoint** — where the policy team keeps the source documents. Their
  system, not ours. A nightly export hands the changed documents to the
  ingestion worker.
- **Ingestion worker** — fetches each document, strips the boilerplate and
  passes the extracted text to the chunker.
- **Chunker** — splits the extracted text into overlapping 800-token chunks
  with their section headings, and hands the chunks to the embedder.
- **Embedder** — runs bge-large, which we host ourselves on the ingestion box,
  over each chunk and upserts the resulting chunk embeddings into the vector
  index.
- **Vector index** — a Qdrant collection of chunk embeddings and their source
  metadata.

## Answering

- **Chat UI** — an internal web app. It sends the user's question to the answer
  service and renders the answer it gets back.
- **Answer service** — orchestrates a request. It sends the query text to the
  retriever, and gets the retrieved context back from it. It then sends a
  prompt containing the question and that context to the Anthropic API, and
  receives the generated answer, which it returns to the chat UI. It also
  writes a trace of every request into the trace store.
- **Retriever** — embeds the query and fetches the matching chunks from the
  vector index, reranks them and returns the retrieved context to the answer
  service.
- **Anthropic API** — external, run by Anthropic. It is the only place we send
  prompt text off our infrastructure.

## Evaluation

- **Trace store** — a ClickHouse table of request traces.
- **Nightly eval job** — pulls sampled traces from the trace store, scores them
  for groundedness with an LLM-as-judge rubric, and writes quality metrics to
  the eval dashboard.
- **Eval dashboard** — a Grafana board the team reviews on Mondays.
