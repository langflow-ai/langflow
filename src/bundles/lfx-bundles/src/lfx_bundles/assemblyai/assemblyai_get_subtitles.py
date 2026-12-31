import assemblyai as aai
from lfx.custom.custom_component.component import Component
from lfx.io import DataInput, DropdownInput, IntInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data


class AssemblyAIGetSubtitles(Component):
    display_name = "AssemblyAI Get Subtitles"
    description = "Export your transcript in SRT or VTT format for subtitles and closed captions"
    documentation = "https://www.assemblyai.com/docs"
    icon = "AssemblyAI"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="Assembly API Key",
            info="Your AssemblyAI API key. You can get one from https://www.assemblyai.com/",
            required=True,
        ),
        DataInput(
            name="transcription_result",
            display_name="Transcription Result",
            info="The transcription result from AssemblyAI",
            required=True,
        ),
        DropdownInput(
            name="subtitle_format",
            display_name="Subtitle Format",
            options=["srt", "vtt"],
            value="srt",
            info="The format of the captions (SRT or VTT)",
        ),
        IntInput(
            name="chars_per_caption",
            display_name="Characters per Caption",
            info="The maximum number of characters per caption (0 for no limit)",
            value=0,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Subtitles", name="subtitles", method="get_subtitles"),
    ]

    def get_subtitles(self) -> Data:
        api_key = self.api_key.strip() if isinstance(self.api_key, str) else ""
        if not api_key:
            error = "AssemblyAI API key is required."
            self.status = error
            return Data(data={"error": error})

        if not self.transcription_result or not isinstance(self.transcription_result.data, dict):
            error = "A valid Transcription Result must be provided."
            self.status = error
            return Data(data={"error": error})

        result_data = self.transcription_result.data

        # check if it's an error message from the previous step
        if result_data.get("error"):
            self.status = result_data["error"]
            return self.transcription_result

        raw_id = result_data.get("id")
        if not isinstance(raw_id, str) or not raw_id.strip():
            raw_id = result_data.get("transcript_id")
        transcript_id = raw_id.strip() if isinstance(raw_id, str) else ""
        if not transcript_id:
            error = "Transcription Result must contain a valid 'id' or 'transcript_id'."
            self.status = error
            return Data(data={"error": error})

        subtitle_format = self.subtitle_format.strip().lower() if isinstance(self.subtitle_format, str) else ""
        if subtitle_format not in {"srt", "vtt"}:
            error = f"Unsupported subtitle format: {self.subtitle_format!r}. Expected 'srt' or 'vtt'."
            self.status = error
            return Data(data={"error": error})

        if self.chars_per_caption is not None and (
            isinstance(self.chars_per_caption, bool)
            or not isinstance(self.chars_per_caption, int)
            or self.chars_per_caption < 0
        ):
            error = "Characters per Caption must be a non-negative integer."
            self.status = error
            return Data(data={"error": error})

        aai.settings.api_key = api_key

        try:
            transcript = aai.Transcript.get_by_id(transcript_id)
        except Exception as e:  # noqa: BLE001
            error = f"Getting transcription failed: {e}"
            logger.debug(error, exc_info=True)
            self.status = error
            return Data(data={"error": error})

        if transcript.status == aai.TranscriptStatus.completed:
            chars_per_caption = (
                self.chars_per_caption if self.chars_per_caption is not None and self.chars_per_caption > 0 else None
            )
            try:
                if subtitle_format == "srt":
                    subtitles = transcript.export_subtitles_srt(chars_per_caption)
                else:
                    subtitles = transcript.export_subtitles_vtt(chars_per_caption)
            except Exception as e:  # noqa: BLE001
                error = f"Exporting subtitles failed: {e}"
                logger.debug(error, exc_info=True)
                self.status = error
                return Data(data={"error": error})

            result = Data(
                subtitles=subtitles,
                format=subtitle_format,
                transcript_id=transcript_id,
                chars_per_caption=chars_per_caption,
            )

            self.status = result
            return result

        error = transcript.error or f"Transcription ended with status: {transcript.status}"
        self.status = error
        return Data(data={"error": error})
