# Perplexity temperature input in lfx-bundles

Saved component `ext:perplexity:PerplexityComponent@official` changes its **Temperature** input from a slider to a number field. The field is now empty by default, so the model's own default applies unless you set a value.

Updating a saved Perplexity node keeps its other inputs, but the editor drops any connection into **Temperature** and does not copy the old slider value. If your flow connected a component to **Temperature**, reconnect it after the update. If your flow relied on a specific temperature, enter it again in the **Temperature** field. Leave the field empty to use the model's default.

Release comparison `lfx-bundles` 1.4.6 to 1.4.7.

- Break identity `2a785d9fad30ede300f7d090df898cf76f78b98b3b711b95edf01c6730746530`
- Previous contract `d9890ed548671724cd189de093b40d0547d526d18841cc1e4216eca396d1de68`
- Target contract `c12d7fc9be746b02e35ab6ad2a311c4fbb681cc94537d7e9a338be9d0dc2cc35`
