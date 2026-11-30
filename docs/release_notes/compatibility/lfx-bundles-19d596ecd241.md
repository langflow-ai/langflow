# MrScraper Web Search contract change in lfx-bundles

Saved component `ext:mrscraper:MrscraperWebSearch@official` (**MrScraper Web Search**) takes a **Search Query** with optional **Country** and **Number of Results**. It keeps the `MrscraperWebSearch` identifier and the `data` output. The **Query or Google URL**, **Raw HTML**, **Format**, **Region**, **Language**, **Page**, **Render JavaScript**, and **Timeout** settings are removed.

Open each saved flow in the flow editor, update the node, and save the flow. Until the node is updated, running it fails with a message that asks for this update. If you run the flow with the CLI, export the updated flow again. Enter the query on the updated node, or reconnect the upstream node to **Search Query**; if the old node used a Google search URL, use its query text. Review downstream components that expected raw HTML.

Release comparison `lfx-bundles` 1.3.11 to 1.3.12.

- Break identity `19d596ecd241a102b3c1cef8701452383684627cffd8fd4f3f71a27e94c137ff`
- Previous contract `5231d1784b618cb075a01c2f23a6cef651f1508f0578eaf7a387179951e5c899`
- Target contract `317857f903b5675494c8474c1341962749c54f0f33f64400d820ebbcacc3f856`
