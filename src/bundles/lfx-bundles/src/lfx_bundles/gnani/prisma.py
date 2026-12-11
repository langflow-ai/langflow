from pathlib import Path

import httpx
from lfx.base.data.storage_utils import read_file_bytes
from lfx.custom import Component
from lfx.io import DropdownInput, FileInput, MultiselectInput, Output, SecretStrInput
from lfx.schema.message import Message
from lfx.utils.file_path_security import component_file_access_scopes, enforce_local_file_access
from lfx.utils.secrets import secret_value_to_str


class GnaniPrismaComponent(Component):
    display_name = "Gnani Prisma"
    description = "Transcribe a recording of up to 30 seconds with Gnani Prisma."
    name = "GnaniPrisma"
    documentation = "https://docs.gnani.ai/api/STT/speech-to-text"
    icon = "AudioLines"

    max_language_hints = 4
    languages = ["bn-IN", "en-IN", "gu-IN", "hi-IN", "kn-IN", "ml-IN", "mr-IN", "pa-IN", "ta-IN", "te-IN"]
    inputs = [
        SecretStrInput(name="api_key", display_name="Gnani API Key", value="GNANI_API_KEY", required=True),
        FileInput(
            name="audio_file",
            display_name="Audio File",
            file_types=["wav", "mp3", "ogg", "flac", "aac", "m4a"],
            required=True,
        ),
        DropdownInput(
            name="model",
            display_name="Model",
            options=["prisma-v3.0", "prisma-v2.5"],
            value="prisma-v3.0",
            real_time_refresh=True,
        ),
        MultiselectInput(
            name="language_codes",
            display_name="Languages",
            options=["indic-auto", *languages],
            value=["indic-auto"],
            required=True,
            info="Select one language for v2.5. For v3.0, select indic-auto or up to four language hints.",
        ),
    ]
    outputs = [Output(name="transcript", display_name="Transcript", method="transcribe")]

    def update_build_config(self, build_config, field_value, field_name=None):
        if field_name == "model":
            options = ["indic-auto", *self.languages] if field_value == "prisma-v3.0" else self.languages
            build_config["language_codes"]["options"] = options
            build_config["language_codes"]["value"] = ["indic-auto" if field_value == "prisma-v3.0" else "en-IN"]
        return build_config

    async def transcribe(self) -> Message:
        codes = self.language_codes
        data = {}
        if self.model == "prisma-v3.0":
            if codes != ["indic-auto"] and not (
                1 <= len(codes) <= self.max_language_hints and set(codes) <= set(self.languages)
            ):
                msg = "Prisma v3.0 requires indic-auto or one to four language codes."
                raise ValueError(msg)
            data["model"] = self.model
        elif self.model != "prisma-v2.5" or len(codes) != 1 or codes[0] not in self.languages:
            msg = "Select a supported Prisma model and one language for v2.5."
            raise ValueError(msg)
        data["language_code"] = ",".join(codes)

        def resolve_local(path: str) -> str:
            return str(enforce_local_file_access(self.resolve_path(path), scope_ids=component_file_access_scopes(self)))

        audio = await read_file_bytes(self.audio_file, resolve_path=resolve_local)
        key = secret_value_to_str(self.api_key, strip=True)
        if not key:
            msg = "A Gnani API key is required."
            raise ValueError(msg)
        async with httpx.AsyncClient(timeout=60) as client:
            response = await client.post(
                "https://api.vachana.ai/stt/v3",
                headers={"X-API-Key-ID": key},
                files={"audio_file": (Path(self.audio_file).name, audio)},
                data=data,
            )
        response.raise_for_status()
        return await Message.create(text=response.json()["transcript"])
