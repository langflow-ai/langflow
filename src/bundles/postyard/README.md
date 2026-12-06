# lfx-postyard

Components for [Postyard](https://postyard.dev) mailboxes as a standalone Langflow Extension Bundle. Postyard hosts
email on your own domains, for people and AI agents.

| Component | Tool name | Permission of the key |
|---|---|---|
| Postyard: List Mailboxes | `postyard_list_mailboxes` | `mail.read` |
| Postyard: List Conversations | `postyard_list_conversations` | `mail.read` |
| Postyard: Read Conversation | `postyard_read_conversation` | `mail.read` |
| Postyard: Create Draft | `postyard_create_draft` | `mail.draft` |
| Postyard: Create Reply Draft | `postyard_create_reply_draft` | `mail.draft` |
| Postyard: Mark Handled | `postyard_mark_handled` | `mail.draft` |
| Postyard: Send Draft | `postyard_send_draft` | `mail.send` |

Drafts wait in the mailbox's Drafts folder, where a person reviews and sends them. Reading never marks mail as read.

## Install

```bash
pip install lfx-postyard
```

The bundle is registered automatically via the `langflow.extensions` entry-point. After install, restart your Langflow
server; the components appear in the palette's **Bundles** section under **Postyard**.

## Configure

In Postyard, open [Agents & API > API keys](https://app.postyard.dev/developer/api-keys) and create a key with the
**Read and draft** preset, limited to the domains the flow may use. Postyard's server refuses every send with it and
answers "not found" for other mailboxes, whatever the flow or its model does. The API can also limit a key to single mailboxes.

**Send Draft** needs a key that has `mail.send`. Give that key only to that component. A draft is sent at most once, and
every send carries an `Idempotency-Key`: if the outcome is unknown, the error names the key to repeat the send with.

## Develop

```bash
cd src/bundles/postyard
pip install -e .
lfx extension validate src/lfx_postyard
pytest tests
```

## Manifest

The extension manifest is shipped at `src/lfx_postyard/extension.json` and points at the bundle at
`components/postyard`. The components register under namespaced IDs such as
`ext:postyard:PostyardCreateDraftComponent@official`.
