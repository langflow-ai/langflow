from lfx.custom.custom_component.component import Component
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame
from lfx.template.field.base import Output

from lfx_postyard._client import api_key_input, picked, run

FIELDS = ("id", "address", "display_name", "aliases", "status", "unread_count")


class PostyardListMailboxesComponent(Component):
    display_name = "Postyard: List Mailboxes"
    description = "List the mailboxes the API key can reach, with their IDs and addresses."
    documentation = "https://postyard.dev/docs"
    icon = "mail"
    name = "PostyardListMailboxes"

    inputs = [api_key_input()]
    # The method name is also the tool name in tool mode. Without `required_inputs`, a tool without inputs of its own
    # would ask the model for the API key.
    outputs = [
        Output(
            display_name="Mailboxes",
            name="mailboxes",
            method="postyard_list_mailboxes",
            tool_mode=True,
            required_inputs=["postyard_api_key"],
        )
    ]

    def postyard_list_mailboxes(self) -> DataFrame:
        page = run(self.postyard_api_key, lambda client: client.mailboxes.list())
        rows = [Data(data=picked(mailbox, FIELDS)) for mailbox in page["data"]]
        self.status = rows
        return DataFrame(rows)
