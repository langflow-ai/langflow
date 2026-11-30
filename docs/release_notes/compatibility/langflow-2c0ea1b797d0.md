# MrScraper Web Search contract change in langflow

Saved component `ext:mrscraper:MrscraperWebSearch@official` (**MrScraper Web Search**) takes a **Search Query** with optional **Country** and **Number of Results**. It keeps the `MrscraperWebSearch` identifier and the `data` output. The **Query or Google URL**, **Raw HTML**, **Format**, **Region**, **Language**, **Page**, **Render JavaScript**, and **Timeout** settings are removed.

Open each saved flow in the flow editor, update the node, and save the flow. Until the node is updated, running it fails with a message that asks for this update. If you run the flow with the CLI, export the updated flow again. Enter the query on the updated node, or reconnect the upstream node to **Search Query**; if the old node used a Google search URL, use its query text. Review downstream components that expected raw HTML.

Release comparison `langflow` 1.13.4 to 1.14.0.

- Break identity `2c0ea1b797d09c190c7c11a0bd109d21f23a4ece6b88af5b4b694ced7b05b1da`
- Previous contract `9e74cda2085488c05db08075ee438db43e0b09f47153dea8c8dc9c219907f514`
- Target contract `317857f903b5675494c8474c1341962749c54f0f33f64400d820ebbcacc3f856`
