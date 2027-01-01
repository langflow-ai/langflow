import math

import assemblyai as aai
from lfx.custom.custom_component.component import Component
from lfx.field_typing.range_spec import RangeSpec
from lfx.io import DataInput, FloatInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data


class AssemblyAITranscriptionJobPoller(Component):
    display_name = "AssemblyAI Poll Transcript"
    description = "Poll for the status of a transcription job using AssemblyAI"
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
            name="transcript_id",
            display_name="Transcript ID",
            info="The ID of the transcription job to poll",
            required=True,
        ),
        FloatInput(
            name="polling_interval",
            display_name="Polling Interval",
            value=3.0,
            info="The polling interval in seconds",
            advanced=True,
            range_spec=RangeSpec(min=3, max=30),
        ),
    ]

    outputs = [
        Output(display_name="Transcription Result", name="transcription_result", method="poll_transcription_job"),
    ]

    def _error_result(self, error: str) -> Data:
        self.status = error
        return Data(data={"error": error})

    def poll_transcription_job(self) -> Data:
        """Polls the transcription status until completion and returns the Data."""
        api_key = self.api_key.strip() if isinstance(self.api_key, str) else ""
        if not api_key:
            return self._error_result("AssemblyAI API key is required.")

        if not self.transcript_id or not isinstance(self.transcript_id.data, dict):
            return self._error_result("A valid Transcript ID data object must be provided.")

        input_data = self.transcript_id.data

        # check if it's an error message from the previous step
        if input_data.get("error"):
            self.status = input_data["error"]
            return self.transcript_id

        raw_id = input_data.get("transcript_id")
        if not isinstance(raw_id, str) or not raw_id.strip():
            raw_id = input_data.get("id")
        transcript_id = raw_id.strip() if isinstance(raw_id, str) else ""
        if not transcript_id:
            return self._error_result("Transcript ID data must contain a valid 'transcript_id' or 'id'.")

        if self.polling_interval is not None and (
            isinstance(self.polling_interval, bool)
            or not isinstance(self.polling_interval, (int, float))
            or not math.isfinite(self.polling_interval)
            or self.polling_interval <= 0
        ):
            return self._error_result("Polling Interval must be a positive number.")

        aai.settings.api_key = api_key
        if self.polling_interval is not None:
            aai.settings.polling_interval = float(self.polling_interval)

        try:
            transcript = aai.Transcript.get_by_id(transcript_id)
        except Exception as e:  # noqa: BLE001
            error = f"Getting transcription failed: {e}"
            logger.debug(error, exc_info=True)
            return self._error_result(error)

        if transcript.status == aai.TranscriptStatus.completed:
            raw_response = transcript.json_response
            if not isinstance(raw_response, dict):
                return self._error_result("Transcription completed, but response payload was invalid.")
            json_response = dict(raw_response)
            text = json_response.pop("text", None)
            utterances = json_response.pop("utterances", None)
            resolved_id = json_response.pop("id", None) or transcript_id
            sorted_data = {"text": text, "utterances": utterances, "id": resolved_id}
            sorted_data.update(json_response)
            data = Data(data=sorted_data)
            self.status = data
            return data

        error = transcript.error or f"Transcription ended with status: {transcript.status}"
        return self._error_result(error)
