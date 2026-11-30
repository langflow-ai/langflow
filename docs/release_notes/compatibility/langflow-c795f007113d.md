# MrScraper Status contract change in langflow

Saved component `ext:mrscraper:MrscraperAccount@official` (**MrScraper Account**, now **MrScraper Status**) no longer has the **Timeout** setting. It keeps the `MrscraperAccount` identifier and the `data` output.

Open each saved flow in the flow editor, update the node, and save the flow. Until the node is updated, running it fails with a message that asks for this update. If you run the flow with the CLI, export the updated flow again. The output keeps selected status fields under `data`, such as `data.tokenUsage`, `data.tokenLimit`, `data.subscriptionItem`, and `data.scraperAllowance`. Review downstream components that read other fields of the account response.

Release comparison `langflow` 1.13.4 to 1.14.0.

- Break identity `c795f007113d3aabe726f30949db7d4d296cfa6eba99a3d43ad64d2cd3308181`
- Previous contract `b3e75539dd0fdc41ec08860d0af553551b834c39576932dde749e25fa9e158b7`
- Target contract `095db1552534598a03c425f0d8b5acd1a157cbe91f4ee7e393ed50ad686ef2ab`
