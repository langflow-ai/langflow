# Merge Flows input rename in langflow

Saved component `MergeFlows` no longer has the `inputs` field. Component reserves that name for its input definitions, so the node failed with a "reserved word" error whenever anything was connected to it. The field is now `merge_inputs`, with the same display name and accepted types.

Saved flows keep loading and run their saved code unchanged. Updating the node drops the edges into the old `inputs` field. After the update, reconnect each upstream output to the Inputs handle and test the flow.

Release comparison `langflow` 1.13.4 to 1.14.0.

- Break identity `ecb2d9b24855ccca501e61f14e7d4bd093b791ad64f390e8e6b56f72cfe41d5d`
- Previous contract `df888dd0debdea23d18b0a763c88a42d8147c72a521370d75aeecf0696e39d51`
- Target contract `4ef78c17e0e225c50f7ca237e8c5a5949de34e5f548d7cebc3dddbbeccd17df9`
