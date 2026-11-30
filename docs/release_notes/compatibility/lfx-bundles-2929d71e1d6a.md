# MrScraper Status contract change in lfx-bundles

Saved component `ext:mrscraper:MrscraperAccount@official` (**MrScraper Account**, now **MrScraper Status**) no longer has the **Timeout** setting. It keeps the `MrscraperAccount` identifier and the `data` output.

Open each saved flow in the flow editor, update the node, and save the flow. Until the node is updated, running it fails with a message that asks for this update. If you run the flow with the CLI, export the updated flow again. The output keeps selected status fields under `data`, such as `data.tokenUsage`, `data.tokenLimit`, `data.subscriptionItem`, and `data.scraperAllowance`. Review downstream components that read other fields of the account response.

Release comparison `lfx-bundles` 1.3.11 to 1.3.12.

- Break identity `2929d71e1d6a4cfd305c4c14177eb5247351d9c36cca15444bcc2e5435a8257b`
- Previous contract `37f47953fba659831f784d2f1601c8e0c35d9056ae9a197a1fd69df560d091d7`
- Target contract `095db1552534598a03c425f0d8b5acd1a157cbe91f4ee7e393ed50ad686ef2ab`
