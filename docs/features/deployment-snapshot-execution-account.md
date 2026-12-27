# Deployment snapshots and the execution account

## Behavior

`GET /api/v1/projects/{project_id}/deployment-snapshot` captures a project's flows for a serving plane. The capture is strict. It keeps a variable reference only when the reference names a variable that exists. Any other value in a bound field, an MCP header, or an MCP environment entry might be a literal secret, so the capture fails with `422` and the error code `snapshot_unsafe`.

By default, the variables that count are those the project's owner holds.

A serving plane can run a project as an account other than the project's owner. On such a plane the variables that the flows read at run time can belong to that execution account. An extension can name the execution account. The snapshot then also keeps references to variables that the execution account holds.

## Extension point

Register a resolver from the `langflow.variable_activation` entry point:

```python
from langflow.services.deployment_artifacts.activation import (
    register_snapshot_execution_account_resolver,
)


async def execution_account(*, session, project_id, project_user_id):
    """Return the user ID that the project's flows run as, or None."""
    ...


register_snapshot_execution_account_resolver(execution_account)
```

The resolver runs inside the snapshot's read-only transaction. Don't write to the database from it.

Pass `None` to remove the resolver and restore the default.
The last registration takes effect.
If an installed extension loads after that call, the extension registers its resolver again.

## Safety properties

- The resolver returns an account, not a list of names. Langflow reads the variable names from that account's own rows, so an extension can't make the capture accept arbitrary text.
- With no resolver registered, the capture behaves as before.
- If the resolver raises an error or returns a value that isn't a user ID, the capture fails with `snapshot_unsafe`.
- If typed deployment variables are enabled and the owner and the execution account hold the same name with different kinds, the capture fails with `snapshot_unsafe`.
- A reference that neither account holds is still refused.

## Scope

Only the deployment snapshot uses the resolver. Project export and deployment packaging still accept the owner's variables alone.
