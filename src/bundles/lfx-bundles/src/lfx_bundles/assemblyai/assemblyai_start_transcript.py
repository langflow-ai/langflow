import os
import stat
from pathlib import Path
from typing import BinaryIO

import assemblyai as aai
from lfx.custom.custom_component.component import Component
from lfx.io import BoolInput, DropdownInput, FileInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data
from lfx.services.deps import get_storage_service


class AssemblyAITranscriptionJobCreator(Component):
    display_name = "AssemblyAI Start Transcript"
    description = "Create a transcription job for an audio file using AssemblyAI with advanced options"
    documentation = "https://www.assemblyai.com/docs"
    icon = "AssemblyAI"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="Assembly API Key",
            info="Your AssemblyAI API key. You can get one from https://www.assemblyai.com/",
            required=True,
        ),
        FileInput(
            name="audio_file",
            display_name="Audio File",
            file_types=[
                "3ga",
                "8svx",
                "aac",
                "ac3",
                "aif",
                "aiff",
                "alac",
                "amr",
                "ape",
                "au",
                "dss",
                "flac",
                "flv",
                "m4a",
                "m4b",
                "m4p",
                "m4r",
                "mp3",
                "mpga",
                "ogg",
                "oga",
                "mogg",
                "opus",
                "qcp",
                "tta",
                "voc",
                "wav",
                "wma",
                "wv",
                "webm",
                "mts",
                "m2ts",
                "ts",
                "mov",
                "mp2",
                "mp4",
                "m4v",
                "mxf",
            ],
            info="The audio file to transcribe (or specify Audio File URL instead)",
            required=False,
        ),
        MessageTextInput(
            name="audio_file_url",
            display_name="Audio File URL",
            info="The URL of the audio file to transcribe (Can be used instead of a File)",
            advanced=True,
        ),
        DropdownInput(
            name="speech_model",
            display_name="Speech Model",
            options=[
                "best",
                "nano",
            ],
            value="best",
            info="The speech model to use for the transcription",
            advanced=True,
        ),
        BoolInput(
            name="language_detection",
            display_name="Automatic Language Detection",
            info="Enable automatic language detection",
            advanced=True,
        ),
        MessageTextInput(
            name="language_code",
            display_name="Language",
            info=(
                """
            The language of the audio file. Can be set manually if automatic language detection is disabled.
            See https://www.assemblyai.com/docs/getting-started/supported-languages """
                "for a list of supported language codes."
            ),
            advanced=True,
        ),
        BoolInput(
            name="speaker_labels",
            display_name="Enable Speaker Labels",
            info="Enable speaker diarization",
        ),
        MessageTextInput(
            name="speakers_expected",
            display_name="Expected Number of Speakers",
            info="Set the expected number of speakers (optional, enter a number)",
            advanced=True,
        ),
        BoolInput(
            name="punctuate",
            display_name="Punctuate",
            info="Enable automatic punctuation",
            advanced=True,
            value=True,
        ),
        BoolInput(
            name="format_text",
            display_name="Format Text",
            info="Enable text formatting",
            advanced=True,
            value=True,
        ),
    ]

    outputs = [
        Output(display_name="Transcript ID", name="transcript_id", method="create_transcription_job"),
    ]

    @staticmethod
    def _is_safe_namespace_id(namespace_id: str) -> bool:
        """Return whether a storage namespace is a single safe path segment."""
        return (
            bool(namespace_id)
            and namespace_id not in {".", ".."}
            and not any(token in namespace_id for token in ("/", "\\", "..", "\x00", ":"))
        )

    def _open_uploaded_audio_file(self) -> BinaryIO | None:
        """Open audio only when its file descriptor resolves inside a trusted storage namespace."""
        storage_service = get_storage_service()
        namespace_ids = set()
        for namespace_id in (self.flow_id, self.user_id):
            normalized_id = str(namespace_id) if namespace_id else ""
            if self._is_safe_namespace_id(normalized_id):
                namespace_ids.add(normalized_id)
        if storage_service is None or not namespace_ids:
            return None

        try:
            trusted_roots = []
            for namespace_id in namespace_ids:
                namespace_path = Path(storage_service.build_full_path(namespace_id, ""))
                storage_root = namespace_path.parent.resolve()
                trusted_root = namespace_path.resolve()
                if trusted_root.is_relative_to(storage_root):
                    trusted_roots.append(trusted_root)

            requested_path = Path(self.audio_file)
            audio_path = requested_path.resolve(strict=True)
        except (OSError, RuntimeError, TypeError, ValueError):
            return None

        if not any(audio_path.is_relative_to(root) for root in trusted_roots):
            return None

        audio_file = None
        try:
            audio_file = requested_path.open("rb")
            opened_stat = os.fstat(audio_file.fileno())
            current_path = requested_path.resolve(strict=True)
            current_stat = current_path.stat()
        except (OSError, RuntimeError, TypeError, ValueError):
            if audio_file is not None:
                audio_file.close()
            return None

        if (
            not stat.S_ISREG(opened_stat.st_mode)
            or not os.path.samestat(opened_stat, current_stat)
            or not any(current_path.is_relative_to(root) for root in trusted_roots)
        ):
            audio_file.close()
            return None

        return audio_file

    def create_transcription_job(self) -> Data:
        aai.settings.api_key = self.api_key

        # Convert speakers_expected to int if it's not empty
        speakers_expected = None
        if self.speakers_expected is not None and str(self.speakers_expected).strip():
            try:
                speakers_expected = int(str(self.speakers_expected).strip())
            except ValueError:
                self.status = "Error: Expected Number of Speakers must be a valid integer"
                return Data(data={"error": "Error: Expected Number of Speakers must be a valid integer"})
            if speakers_expected < 1:
                self.status = "Error: Expected Number of Speakers must be at least 1"
                return Data(data={"error": "Error: Expected Number of Speakers must be at least 1"})

        language_code = self.language_code.strip() if isinstance(self.language_code, str) else self.language_code
        language_code = language_code or None

        config = aai.TranscriptionConfig(
            speech_model=self.speech_model,
            language_detection=self.language_detection,
            language_code=language_code,
            speaker_labels=self.speaker_labels,
            speakers_expected=speakers_expected,
            punctuate=self.punctuate,
            format_text=self.format_text,
        )

        audio = None
        uploaded_audio = None
        audio_file = self.audio_file.strip() if isinstance(self.audio_file, str) else self.audio_file
        audio_file_url = self.audio_file_url.strip() if isinstance(self.audio_file_url, str) else self.audio_file_url
        if audio_file:
            if audio_file_url:
                logger.warning("Both an audio file and an audio URL were specified. The audio URL was ignored.")

            uploaded_audio = self._open_uploaded_audio_file()
            if uploaded_audio is None:
                self.status = "Error: Audio file not found"
                return Data(data={"error": "Error: Audio file not found"})
        elif audio_file_url:
            audio = audio_file_url
        else:
            self.status = "Error: Either an audio file or an audio URL must be specified"
            return Data(data={"error": "Error: Either an audio file or an audio URL must be specified"})

        try:
            if uploaded_audio is not None:
                with uploaded_audio:
                    transcript = aai.Transcriber().submit(uploaded_audio, config=config)
            else:
                transcript = aai.Transcriber().submit(audio, config=config)
        except Exception as e:  # noqa: BLE001
            logger.debug("Error submitting transcription job", exc_info=True)
            self.status = f"An error occurred: {e}"
            return Data(data={"error": f"An error occurred: {e}"})

        if transcript.error:
            self.status = transcript.error
            return Data(data={"error": transcript.error})
        result = Data(data={"transcript_id": transcript.id})
        self.status = result
        return result
