# MCP input-schema compatibility warnings

An MCP-enabled flow is live as soon as its graph is saved. The save compares the
schema from the previously saved graph with the schema from the incoming graph,
using the same schema generator as MCP tool discovery. The comparison runs before
the saved graph is replaced, while the existing write lock is held.

The check reports added required properties, optional properties becoming
required, and removed enum values. Each warning includes a synthetic caller
payload that validates against the earlier schema but not the new schema.
Warnings are returned with a successful flow save and shown as notices in the
editor, including after autosaves. They are not saved as flow metadata or used
to reject a write.

The existing MCP schema generator does not advertise enum constraints, so enum
removal currently applies only when the comparison helper receives schemas that
contain them. This is not a general JSON Schema subsumption checker. The feature
does not add a separate publish operation, change input schema generation, or
validate arbitrary nested schema changes.
