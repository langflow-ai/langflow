# Astra DB Graph retirement in lfx-datastax

Saved component `ext:datastax:AstraDBGraphVectorStoreComponent@official` is retired in the target contract. langchain-astradb 1.0 removed `AstraDBGraphVectorStore`, so this node failed with an import error on every run. The node and its settings still load, while execution requires manual replacement.

Replace the saved Astra DB Graph node manually with the Graph RAG component connected to an Astra DB vector store. Set the Graph RAG edge definition to the metadata links the graph store used, reconnect its edges, and test the flow. Graph RAG outputs search results, not a vector store, so connect any component that needs a vector store to the Astra DB vector store directly; Graph RAG traversal then applies to search results only.

Release comparison `lfx-datastax` 0.3.2 to 0.3.4.

- Break identity `dfbc0a791d5b2cab00d4b658e0b6124322ecb330ca014435944967034a745723`
- Previous contract `9d48c08d810ed4ae0669d67543590dee2fc5de775c645532e492f1c0f7b2cc35`
- Target contract `276eeb9f98b3a406aa56d8f62669ad626c7dd13c84e85e749e9205e45f5420d1`
