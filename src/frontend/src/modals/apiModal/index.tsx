import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Separator } from "@/components/ui/separator";
import { CustomAPIGenerator } from "@/customization/components/custom-api-generator";
import { CustomLink } from "@/customization/components/custom-link";
import { hasFlowEdits } from "@/hooks/flows/editable-draft-graph";
import { handleBlockedSave } from "@/hooks/flows/handle-blocked-save";
import useAutoSaveFlow from "@/hooks/flows/use-autosave-flow";
import useAuthStore from "@/stores/authStore";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import { isEndpointNameValid } from "@/utils/utils";
import "ace-builds/src-noconflict/ext-language_tools";
import "ace-builds/src-noconflict/mode-python";
import "ace-builds/src-noconflict/theme-github";
import "ace-builds/src-noconflict/theme-twilight";
import { type ChangeEvent, type ReactNode, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { useShallow } from "zustand/react/shallow";
import IconComponent from "../../components/common/genericIconComponent";
import { useTweaksStore } from "../../stores/tweaksStore";
import BaseModal from "../baseModal";
import APITabsComponent from "./codeTabs/code-tabs";

const MAX_LENGTH = 20;
const MIN_LENGTH = 1;

export default function ApiModal({
  children,
  open: myOpen,
  setOpen: mySetOpen,
}: {
  children: ReactNode;
  open?: boolean;
  setOpen?: (a: boolean | ((o?: boolean) => boolean)) => void;
}) {
  const { t } = useTranslation();
  const _autoLogin = useAuthStore((state) => state.autoLogin);
  const nodes = useFlowStore((state) => state.nodes);
  // API exposure is managed per-parameter on the node (LE-1810) — this
  // secondary modal only edits the endpoint name now.
  const [openEndpointName, setOpenEndpointName] = useState(false);
  const [open, setOpen] =
    mySetOpen !== undefined && myOpen !== undefined
      ? [myOpen, mySetOpen]
      : useState(false);
  const initialSetup = useTweaksStore((state) => state.initialSetup);

  const flowEndpointName = useFlowStore(
    useShallow((state) => state.currentFlow?.endpoint_name),
  );

  const currentFlowId = useFlowStore(
    useShallow((state) => state.currentFlow?.id),
  );

  const [endpointName, setEndpointName] = useState(flowEndpointName ?? "");
  const [validEndpointName, setValidEndpointName] = useState(true);

  const handleEndpointNameChange = (event: ChangeEvent<HTMLInputElement>) => {
    const { value } = event.target;
    // Validate the endpoint name
    // use this regex r'^[a-zA-Z0-9_-]+$'
    const isValid = isEndpointNameValid(event.target.value, MAX_LENGTH);
    setValidEndpointName(isValid);

    // Only update if valid and meets minimum length (if set)
    if (isValid && value.length >= MIN_LENGTH) {
      setEndpointName!(value);
    } else if (value.length === 0) {
      // Always allow empty endpoint name (it's optional)
      setEndpointName!("");
    }
  };

  useEffect(() => {
    if (open && currentFlowId) initialSetup(nodes, currentFlowId);
  }, [open]);

  const autoSaving = useFlowsManagerStore((state) => state.autoSaving);
  const { enqueue } = useAutoSaveFlow();
  const setCurrentFlow = useFlowStore((state) => state.setCurrentFlow);

  function handleSave(): void {
    const flow = useFlowStore.getState().currentFlow;
    if (!flow) return;
    const newFlow = { ...flow, endpoint_name: endpointName || null };

    if (autoSaving) {
      const endpointChanged =
        newFlow.endpoint_name !== (flowEndpointName ?? null);
      if (endpointChanged) {
        enqueue(newFlow, { metadataOnly: "endpoint" }).catch(handleBlockedSave);
      } else if (
        hasFlowEdits(newFlow, useFlowsManagerStore.getState().currentFlow)
      ) {
        enqueue().catch(handleBlockedSave);
      }
    } else {
      setCurrentFlow(newFlow);
    }
  }

  useEffect(() => {
    if (!openEndpointName && endpointName !== flowEndpointName) handleSave();
    else if (openEndpointName) {
      setEndpointName(flowEndpointName ?? "");
    }
  }, [openEndpointName]);

  return (
    <>
      <BaseModal
        closeButtonClassName="!top-3"
        open={open}
        setOpen={setOpen}
        size="medium"
        className="pt-4"
      >
        <BaseModal.Trigger asChild>{children}</BaseModal.Trigger>
        <BaseModal.Header
          description={
            <span className="pr-2">
              {t("modal.api.description")}{" "}
              <CustomLink
                to="/settings/api-keys"
                className="text-accent-pink-foreground"
              >
                {" "}
                {t("modal.api.createApiKey")}
              </CustomLink>{" "}
              {t("modal.api.descriptionSuffix")}
            </span>
          }
        >
          <IconComponent
            name="Code2"
            className="h-6 w-6 text-foreground"
            aria-hidden="true"
          />
          <span className="pl-2">{t("modal.api.title")}</span>
          {nodes.length > 0 && (
            <div className="border-r-1 absolute right-12 flex items-center text-mmd font-medium leading-[16px]">
              <Button
                variant="ghost"
                size="icon"
                className="h-8 select-none px-3"
                onClick={() => setOpenEndpointName(true)}
                data-testid="endpoint-name-button"
              >
                <IconComponent name="Link" className="h-3.5 w-3.5" />
                <span>{t("modal.api.endpointName")}</span>
              </Button>
              <Separator orientation="vertical" className="ml-2 h-8" />
            </div>
          )}
        </BaseModal.Header>
        <BaseModal.Content overflowHidden>
          {open && (
            <>
              <CustomAPIGenerator isOpen={open} />
              <APITabsComponent />
            </>
          )}
        </BaseModal.Content>
      </BaseModal>

      <BaseModal
        open={openEndpointName}
        setOpen={setOpenEndpointName}
        size="smaller"
      >
        <BaseModal.Header>
          <IconComponent name="Link" className="text-f h-6 w-6" />
          <span className="pl-2">{t("modal.api.endpointName")}</span>
        </BaseModal.Header>
        <BaseModal.Content overflowHidden className="flex flex-col gap-4">
          <Label>
            <div className="edit-flow-arrangement mt-2">
              <span className="shrink-0 text-mmd font-medium">
                {t("modal.api.endpointName")}
              </span>
              {!validEndpointName && (
                <span className="edit-flow-span">
                  {t("modal.api.endpointValidation", {
                    maxLength: MAX_LENGTH,
                  })}
                </span>
              )}
            </div>
            <Input
              className="nopan nodelete nodrag noflow mt-2 font-normal"
              onChange={handleEndpointNameChange}
              type="text"
              name="endpoint_name"
              value={endpointName ?? ""}
              placeholder={t("modal.api.endpointPlaceholder")}
              maxLength={MAX_LENGTH}
              minLength={MIN_LENGTH}
              id="endpoint_name"
            />
          </Label>
        </BaseModal.Content>
      </BaseModal>
    </>
  );
}
