import { useTranslation } from "react-i18next";
import { ENABLE_FILES_ON_PLAYGROUND } from "@/customization/feature-flags";
import type { FilePreviewType } from "@/types/components";
import FilePreviewDisplay from "../../utils/file-preview-display";
import type { AudioRecordingState } from "../hooks/use-audio-recording";
import AudioButton from "./audio-button";
import ButtonSendWrapper from "./button-send-wrapper";
import LiveVoiceButton from "./live-voice-button";
import TextAreaWrapper from "./text-area-wrapper";
import UploadFileButton from "./upload-file-button";

interface InputWrapperProps {
  isBuilding: boolean;
  checkSendingOk: (event: React.KeyboardEvent<HTMLTextAreaElement>) => boolean;
  send: () => void;
  noInput: boolean;
  chatValue: string;
  inputRef: React.RefObject<HTMLTextAreaElement | null>;
  files: FilePreviewType[];
  isDragging: boolean;
  handleDeleteFile: (file: FilePreviewType) => void;
  fileInputRef: React.RefObject<HTMLInputElement | null>;
  handleFileChange: (event: React.ChangeEvent<HTMLInputElement>) => void;
  handleButtonClick: () => void;
  audioRecordingState: AudioRecordingState;
  onStartRecording: () => void;
  onStopRecording: () => void;
  isAudioSupported: boolean;
}

const InputWrapper = ({
  isBuilding,
  checkSendingOk,
  send,
  noInput,
  chatValue,
  inputRef,
  files,
  isDragging,
  handleDeleteFile,
  fileInputRef,
  handleFileChange,
  handleButtonClick,
  audioRecordingState,
  onStartRecording,
  onStopRecording,
  isAudioSupported,
}: InputWrapperProps) => {
  const { t } = useTranslation();
  // Padding reserves room for the delete button, which overhangs each
  // thumbnail and would otherwise be clipped by the scroll container.
  const classNameFilePreview = `flex w-full items-center gap-3 overflow-auto px-2 pb-2 pt-3`;

  const onClick = (e: React.MouseEvent<HTMLDivElement>) => {
    const target = e.target as HTMLElement;
    if (target.closest("textarea,button,input,[role='button']")) {
      return;
    }
    inputRef.current?.focus();
    inputRef.current?.setSelectionRange(
      inputRef.current.value.length,
      inputRef.current.value.length,
    );
  };

  const onMouseDown = (e: React.MouseEvent<HTMLDivElement>) => {
    const target = e.target as HTMLElement;
    if (target.closest("textarea,button,input,[role='button']")) {
      return;
    }
    e.stopPropagation();
    e.preventDefault();
  };
  return (
    <div className="relative flex w-full flex-col">
      {/* Input container */}
      <div
        data-testid="input-wrapper"
        className="flex w-full flex-col rounded-md border border-control bg-muted p-3 cursor-text hover:border-muted-foreground focus-within:border-primary"
        onClick={onClick}
        onMouseDown={onMouseDown}
        role="group"
        aria-label={t("playgroundComponent.focusChatInput")}
      >
        {/* Text input area */}
        <div className="w-full">
          <TextAreaWrapper
            CHAT_INPUT_PLACEHOLDER={t("chat.inputPlaceholderSend")}
            isBuilding={isBuilding}
            checkSendingOk={checkSendingOk}
            send={send}
            noInput={noInput}
            chatValue={chatValue}
            inputRef={inputRef}
            files={files}
            isDragging={isDragging}
          />
        </div>

        {/* File preview section */}
        {files.length > 0 && (
          <div className={classNameFilePreview}>
            {files.map((file) => (
              <FilePreviewDisplay
                file={file.file}
                loading={file.loading}
                error={file.error}
                showDelete={true}
                onDelete={() => {
                  handleDeleteFile(file);
                }}
                variant="compact"
                key={file.id}
              />
            ))}
          </div>
        )}

        {/* Buttons row */}
        <div className="flex items-center justify-between w-full pt-3">
          <div className="flex-shrink-0">
            {ENABLE_FILES_ON_PLAYGROUND && (
              <UploadFileButton
                isBuilding={isBuilding}
                fileInputRef={fileInputRef}
                handleFileChange={handleFileChange}
                handleButtonClick={handleButtonClick}
              />
            )}
          </div>

          <div className="flex items-center gap-2 flex-shrink-0">
            <LiveVoiceButton isBuilding={isBuilding} />
            <AudioButton
              isBuilding={isBuilding}
              recordingState={audioRecordingState}
              onStartRecording={onStartRecording}
              onStopRecording={onStopRecording}
              isSupported={isAudioSupported}
            />
            <ButtonSendWrapper
              isBuilding={isBuilding}
              send={send}
              noInput={noInput}
              chatValue={chatValue}
              files={files}
            />
          </div>
        </div>
      </div>
    </div>
  );
};

export default InputWrapper;
