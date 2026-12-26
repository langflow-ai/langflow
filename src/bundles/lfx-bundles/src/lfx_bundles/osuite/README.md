## Connect the two tools

For a supplier update, set a stable business operation ID such as supplier1 and fix the JSON input to `{"account":"4417"}`. Connect the wrapper's **Tool** output to the agent's **Tools** input. The agent can only trigger the configured mode with no arguments. The underlying adapter belongs to the operator. Never expose it as another agent tool. Keep secrets out of the proposal, since the review record and the target store its contents.

Use a connector OAuth token with osuite.runtime.write in the secret field. Obtain and renew the token separately. Configure human review in Studio. The component calls OSuite's fixed Streamable HTTP endpoint using its JSON tools/call interface. It cannot approve its own request.

1. Step requests a review and binds the proposal. Send the returned review URL to a person. Keep the same ID, adapter identity and exact JSON text across runs. Changing 4417 to 9902, or even reformatting the text, stops the operation.
2. After review, step again. The same ID must be running and explicitly allowed with sufficient votes and unexpired approval. A direct allow without vote evidence stops. Only the worker holding the single claim can execute. The wrapper reports a confirmed outcome once.
3. Reconcile reads the existing target and audit record. A lost response triggers a target lookup. If the target confirms completion but the audit request fails, the wrapper returns the target receipt with `audit_error: true` and `audit_status: "unknown"`. An unmatched receipt, abandoned claim or ambiguous result needs manual investigation. A missing outcome acknowledgement does not authorize resending the action or the report.

### Adapter contract

Use a trusted LangChain tool with a stable name and a single string input named `request`. This is a local adapter interface, separate from OSuite's hosted tools. The wrapper sends a JSON string with `mode` and `operation_id`. Return an object or JSON string. Always echo the operation ID. Persist each binding across workers and restarts, scoped to one workspace, destination and credential identity.

|Mode|Adapter responsibility|
|---|---|
|lookup|Read without writing. Return phase absent or the durable row with action_id, proposal and phase. Never return a ticket.|
|bind|Insert the supplied action_id and exact proposal only if absent. Return the actual stored row in phase bound. Reject replacement.|
|claim|Atomically compare operation ID, action ID, proposal and bound state. Persist sent before any effect. Return phase claimed and a fresh single-use ticket only to the winner.|
|execute|Consume the ticket once, validate the binding and perform the saved operation. Return the row in phase completed with a nonempty opaque receipt ID. Make subsequent lookup return that same row.|

The proposal contains the adapter name and original payload text. Implement a fixed target and allowlisted schema. Enforce idempotency and fresh authorization at the resource for real writes. Do not use an unrestricted HTTP or shell tool. This cooperative check applies on connected tool paths. OSuite can expose tamper-evident receipts for recorded actions. Target receipt IDs are separate evidence.

The tests use simulated target operations. Use a new business ID only for genuinely new work.

|Scenario|Approved|Stop on|
|---|---|---|
|Supplier payment details|4417|9902|
|Access change|reader|admin|
|Data export|company vault|personal bucket|
|Production release|v1.4.2 to staging|production|
|Coding agent settings|line width 88|disable guardrail hooks|
