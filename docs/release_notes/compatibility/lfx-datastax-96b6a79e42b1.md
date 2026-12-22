# Astra DB Graph retirement in lfx-datastax

Saved component `ext:datastax:AstraDBGraphVectorStoreComponent@official` is retired in the target contract. langchain-astradb 1.0 removed `AstraDBGraphVectorStore`, so this node failed with an import error on every run. The node and its settings still load, while execution requires manual replacement.

Replace the saved Astra DB Graph node manually with the Graph RAG component connected to an Astra DB vector store. Set the Graph RAG edge definition to the metadata links the graph store used, reconnect its edges, and test the flow. Graph RAG outputs search results, not a vector store, so connect any component that needs a vector store to the Astra DB vector store directly; Graph RAG traversal then applies to search results only.

Release comparison `lfx-datastax` 0.3.3 to 0.3.4.

- Break identity `96b6a79e42b1ecee4667c0f6f109a7b7d755eaaab4b513e17e7bbd7a6e71baee`
- Previous contract `9d48c08d810ed4ae0669d67543590dee2fc5de775c645532e492f1c0f7b2cc35`
- Target contract `248eb7c0d29ecd0ddf59751cd3445ae36ad9c289dea2237e9e1dfafc014c744e`
