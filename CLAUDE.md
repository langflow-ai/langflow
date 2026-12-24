# CLAUDE.md

@AGENTS.md
@.claude/CLAUDE.md

This project uses [AGENTS.md](https://agents.md/) as the standard for providing context to AI coding agents. The `@AGENTS.md` import above tells Claude Code to load `AGENTS.md` automatically; other tools that natively support `AGENTS.md` will pick it up directly. The `@.claude/CLAUDE.md` import loads the local hard-rules file (gitignored) that mirrors the PostToolUse hook policy.

## Documentation

Write feature notes in `docs/features/`. That folder is not published. Follow the [Google Developer Documentation Style Guide](https://developers.google.com/style) for feature notes and user-facing docs.

User-facing pages live in `docs/docs/` and `docs/versioned_docs/`, with navigation in `docs/sidebars.js`. Edit those only when the task is a user-facing docs change the docs writer should review. A pull request that touches `docs/` flags the docs team. That notice is optional and does not block merge.

Never use a `/next` path in a link, redirect, or published URL. Link to another page with a relative file path, such as `./upgrade-check.mdx`. Use a root slug only for a page that also exists on the default version. Add a redirect only when its destination exists on the default version.

Released model docs are generated at version cut and committed under `docs/static/llms.txt` and `docs/static/llms/<version>/`. Leave those files unchanged.

## Verification

After code changes, run `make lint` and `make unit_tests` (backend). Use `make format_backend` and `make format_frontend` to format before opening a PR.
