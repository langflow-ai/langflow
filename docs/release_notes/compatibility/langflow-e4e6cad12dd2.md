# Astra DB Graph retirement in langflow

Saved component `ext:datastax:AstraDBGraphVectorStoreComponent@official` is retired in the target contract. langchain-astradb 1.0 removed `AstraDBGraphVectorStore`, so this node failed with an import error on every run. The node and its settings still load, while execution requires manual replacement.

Replace the saved Astra DB Graph node manually with the Graph RAG component connected to an Astra DB vector store. Set the Graph RAG edge definition to the metadata links the graph store used, reconnect its edges, and test the flow. Graph RAG outputs search results, not a vector store, so connect any component that needs a vector store to the Astra DB vector store directly; Graph RAG traversal then applies to search results only.

Release comparison `langflow` 1.13.5 to 1.14.0.

- Break identity `e4e6cad12dd2ae93dcbbe390bf26de09ab23d438488cfe03ad660580b72987f0`
- Previous contract `a93be040bde0b453d20bb89d9fe65498a6069966cea4205a8b44326d460033dd`
- Target contract `276eeb9f98b3a406aa56d8f62669ad626c7dd13c84e85e749e9205e45f5420d1`
