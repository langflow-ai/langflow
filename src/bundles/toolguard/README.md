# lfx-toolguard

`lfx-toolguard` is the standalone Langflow extension that provides the
`PoliciesComponent` and its ToolGuard runtime integration.

It is installed by the full `langflow` distribution. Users of `lfx` or
`langflow-base` can opt in with the compatibility extras:

```bash
uv pip install "lfx[toolguard]"
uv pip install "langflow-base[toolguard]"
```

The `toolguard` package doesn't support Python 3.15 yet, so the extension
doesn't install it there. On Python 3.15, `PoliciesComponent` still appears in
the palette but raises an error when it runs. Use Python 3.11 to 3.14 for
policies.
