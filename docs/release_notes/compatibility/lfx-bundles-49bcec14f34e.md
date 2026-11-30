# MrScraper Scrape HTML contract change in lfx-bundles

Saved component `ext:mrscraper:MrscraperFetchHtml@official` (**MrScraper Scraper API**, now **MrScraper Scrape HTML**) always requests HTML. It keeps the `MrscraperFetchHtml` identifier and the `data` output. The **HTML**, **Markdown**, **Super**, **Proxy Country**, **Use Proxy**, **Custom Proxy**, **Bypass Proxy**, **Cookie Jar**, **Target Headers**, **Stream**, and **Discard Token Secret** settings are removed, **Visit Home Page First** becomes **Warm Start**, and **Max Retries** becomes a text field that is blank for no limit.

Open each saved flow in the flow editor, update the node, review its settings, and save the flow. Until the node is updated, running it fails with a message that asks for this update. If you run the flow with the CLI, export the updated flow again. The update keeps the **Screenshot** switch, the **Token Cap** and **Max Retries** values, and the **Visit Home Page First** value as **Warm Start**. **Token Cap** accepts a whole number of 1 or more; clear it for no cap. Reconnect any edge that went into **Max Retries** or a removed setting. Use **MrScraper Scrape Markdown** for Markdown and **MrScraper Get Screenshot** for a standalone screenshot. Results are always saved to the dashboard Result tab.

Release comparison `lfx-bundles` 1.3.11 to 1.3.12.

- Break identity `49bcec14f34e3279119986957497a214be42bed78c0a0dbe64b2596e9caf0e00`
- Previous contract `064be7425199cba9d88dacf55bebb3860b194a27e963f36cccc7682ec112b234`
- Target contract `a51c2eb7a0d1e7c0ce93345de9b7c7876a6b0f4681f9c256866024714cf02166`
