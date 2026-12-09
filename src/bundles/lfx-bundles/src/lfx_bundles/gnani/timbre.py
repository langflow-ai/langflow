from base64 import b64encode

import httpx
from lfx.custom import Component
from lfx.io import DropdownInput, MessageTextInput, Output, SecretStrInput
from lfx.schema.content_types import AudioContent, ContentBlock
from lfx.schema.message import Message
from lfx.utils.secrets import secret_value_to_str


class GnaniTimbreComponent(Component):
    display_name = "Gnani Timbre"
    description = "Generate a playable audio message with Gnani Timbre."
    name = "GnaniTimbre"
    icon = "Speech"
    documentation = "https://docs.gnani.ai/api/TTS/tts-inference"

    voices = {
        "timbre-v3.0": [
            "Anitasingh",
            "Arko",
            "Avinash",
            "Chetana",
            "Devansh",
            "Harshad",
            "Kalpana",
            "Lakshmi",
            "Lakshmidevi",
            "Mahendra",
            "Manjunath",
            "Neelam",
            "Nitin",
            "Prakash",
            "Priyasharm",
            "Rahulmehta",
            "Rajeev",
            "Rajni",
            "Rakesh",
            "Rekha",
            "Riyaa",
            "Santosh",
            "Shivani",
            "Shruthi",
            "Shubham",
            "Sneha",
            "Sohini",
            "Sunaina",
            "Swathi",
            "Tarika",
            "Vasudha",
            "Vikramdasu",
            "Vinod",
            "Yashraj",
        ],
        "timbre-v2.5": [
            "Ambuja",
            "Asmita",
            "Bhavna",
            "Brinda",
            "Chitra",
            "Deepak",
            "Devika",
            "Dhruva",
            "Falak",
            "Girish",
            "Hemraj",
            "Ishaan",
            "Jalaj",
            "Jwala",
            "Kaveri",
            "Kavin",
            "Kirra",
            "Lavanya",
            "Lehara",
            "Mehuli",
            "Nalini",
            "Noopur",
            "Omkar",
            "Poorvi",
            "Pranav",
            "Reshma",
            "Riyaan",
            "Roopesh",
            "Saanvi",
            "Shlok",
            "Suhana",
            "Trisha",
            "Trupti",
            "Urmila",
            "Varuni",
            "Vedika",
            "Veera",
            "Vikrant",
            "Yashvi",
            "Yukti",
            "Zahira",
            "Zayan",
        ],
    }
    speeds = {"timbre-v3.0": ["0.8", "1.0", "1.2"], "timbre-v2.5": ["0.85", "1.0", "1.15"]}
    languages = ["auto", "bn-IN", "en-IN", "gu-IN", "hi-IN", "kn-IN", "ml-IN", "mr-IN", "pa-IN", "ta-IN", "te-IN"]
    formats = {"wav": "audio/wav", "mp3": "audio/mpeg", "ogg": "audio/ogg"}
    max_characters = 2048

    inputs = [
        SecretStrInput(name="api_key", display_name="Gnani API Key", value="GNANI_API_KEY", required=True),
        MessageTextInput(name="input_text", display_name="Text", required=True),
        DropdownInput(
            name="model", display_name="Model", options=list(voices), value="timbre-v3.0", real_time_refresh=True
        ),
        DropdownInput(name="voice", display_name="Voice", options=voices["timbre-v3.0"], value="Shivani"),
        DropdownInput(name="language", display_name="Language", options=languages, value="auto"),
        DropdownInput(name="speed", display_name="Speed", options=speeds["timbre-v3.0"], value="1.0", advanced=True),
        DropdownInput(name="container", display_name="Audio Format", options=list(formats), value="wav", advanced=True),
    ]
    outputs = [Output(name="audio", display_name="Audio Message", method="synthesize")]

    def update_build_config(self, build_config, field_value, field_name=None):
        if field_name == "model" and field_value in self.voices:
            languages = [*self.languages, "hi-en"] if field_value == "timbre-v2.5" else self.languages
            for name, options, default in (
                ("voice", self.voices[field_value], "Shivani" if field_value == "timbre-v3.0" else "Kaveri"),
                ("speed", self.speeds[field_value], "1.0"),
                ("language", languages, "auto"),
            ):
                field = build_config[name]
                field["options"] = options
                if field.get("value") not in options:
                    field["value"] = default
        return build_config

    async def synthesize(self) -> Message:
        if not self.input_text.strip() or len(self.input_text) > self.max_characters:
            msg = "Timbre requires text of up to 2,048 characters."
            raise ValueError(msg)
        if self.voice not in self.voices.get(self.model, []) or self.speed not in self.speeds[self.model]:
            msg = "Choose a voice and speed supported by the selected Timbre model."
            raise ValueError(msg)
        key = secret_value_to_str(self.api_key, strip=True)
        if not key:
            msg = "A Gnani API key is required."
            raise ValueError(msg)
        async with httpx.AsyncClient(timeout=60) as client:
            response = await client.post(
                "https://api.vachana.ai/api/v1/tts/inference",
                headers={"X-API-Key-ID": key},
                json={
                    "text": self.input_text,
                    "model": self.model,
                    "voice": self.voice,
                    "language": self.language,
                    "speed": float(self.speed),
                    "audio_config": {"container": self.container, "sample_rate": 24000},
                },
            )
        response.raise_for_status()
        audio = AudioContent(base64=b64encode(response.content).decode("ascii"), mime_type=self.formats[self.container])
        return await Message.create(content_blocks=[ContentBlock(title="Generated speech", contents=[audio])])
