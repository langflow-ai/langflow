# Request variables in a Run Flow child

## Behavior

A run can carry request variables. The v1 run endpoints read them from `X-LANGFLOW-GLOBAL-VAR-*` headers or from `context.request_variables` in the request body. The v2 workflow API reads them from the body `globals` field. A component reads them before stored variables and environment variables.

The Run Flow component passes the parent run's request variables to the flow it runs. The child reads them only when the caller that started the run owns the child flow.

| Caller | Child flow | What the child reads |
| --- | --- | --- |
| Owns the child | Any | The parent's request variables, added to any the child already carries. |
| Does not own the child (shared, public, or anonymous run) | Any | Its own stored variables and environment fallback. The parent's request variables stay with the parent. |

`x-api-key` and `authorization` never reach a child, even for the owner. Those are the caller's transport credentials, not variables the child should read.

The same rule covers a fresh child graph, a child served from the Run Flow cache, and a child an agent calls as a tool.

## Why the owner check

The run endpoints check request variables against the flow a request names: `_reject_shared_secret_variable_overrides` on v1, and an inline check of `globals` on v2. That check refuses a non-owner's override when it could redirect the owner's hidden credential. It never sees the flows that flow runs through Run Flow.

Forwarding to every caller would let a non-owner of a shared parent override variables in a child that holds a hidden credential the check would have refused. An owner may override any variable in their own flow, so ownership of the child is enough.

`langflow.helpers.flow.run_flow` makes the decision, because it holds the freshly authorized child flow row. The Run Flow component only hands over the parent's variables. The lfx-only `run_flow` fallback has no flow store, cannot tell who owns the child, and ignores the variables.

## Testing note

The child receives the variables inside `langflow.helpers.flow.run_flow`, after the ownership check. A reproduction that replaces `run_flow` with a stub and reads `kwargs["graph"].context` will not see them on the child graph. The backend tests run the real path.

## Tests

- `src/backend/tests/unit/base/tools/test_run_flow_request_variables.py`
- `src/lfx/tests/unit/base/tools/test_run_flow.py`
  - `test_cached_child_graph_uses_current_parent_request_variables`
  - `test_standalone_run_flow_does_not_forward_request_variables`
