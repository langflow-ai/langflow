import * as Form from "@radix-ui/react-form";
import { cloneDeep } from "lodash";
import { useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { useIsFlowReadOnly } from "@/contexts/permissionsContext";
import { handleBlockedSave } from "@/hooks/flows/handle-blocked-save";
import useSaveFlow from "@/hooks/flows/use-save-flow";
import useAlertStore from "@/stores/alertStore";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import type { FlowType } from "@/types/flow";
import EditFlowSettings from "../editFlowSettingsComponent";

type FlowSettingsComponentProps = {
  flowData?: FlowType;
  close: () => void;
  open: boolean;
};

const updateFlowWithFormValues = (
  baseFlow: FlowType,
  newName: string,
  newDescription: string,
  newLocked: boolean,
): FlowType => {
  const newFlow = cloneDeep(baseFlow);
  newFlow.name = newName;
  newFlow.description = newDescription;
  newFlow.locked = newLocked;
  return newFlow;
};

const buildInvalidNameList = (
  allFlows: FlowType[] | undefined,
  currentFlowName: string | undefined,
): string[] => {
  if (!allFlows) return [];
  const names = allFlows.map((f) => f?.name ?? "");
  return names.filter((n) => n !== (currentFlowName ?? ""));
};

const isSaveDisabled = (
  flow: FlowType | undefined,
  invalidNameList: string[],
  name: string,
  description: string,
  locked: boolean,
): boolean => {
  if (!flow) return true;
  const isNameChangedAndValid =
    !invalidNameList.includes(name) && flow.name !== name;
  const isDescriptionChanged = (flow.description ?? "") !== description;
  const isLockedChanged = (flow.locked ?? false) !== locked;
  return !(isNameChangedAndValid || isDescriptionChanged || isLockedChanged);
};

const FlowSettingsComponent = ({
  flowData,
  close,
  open,
}: FlowSettingsComponentProps): JSX.Element => {
  const { t } = useTranslation();
  const saveFlow = useSaveFlow();
  const currentFlow = useFlowStore((state) =>
    flowData ? undefined : state.currentFlow,
  );
  const setCurrentFlow = useFlowStore((state) => state.setCurrentFlow);
  // A flow card (`flowData`) must not use the registered autosave: it may
  // belong to an editor that is gone or holds a different flow.
  const pendingAutoSave = useFlowStore((state) =>
    flowData ? undefined : state.autoSaveFlow,
  );
  const setSuccessData = useAlertStore((state) => state.setSuccessData);
  const flows = useFlowsManagerStore((state) => state.flows);
  const flow = flowData ?? currentFlow;
  const isReadOnly = useIsFlowReadOnly(flow?.id);
  const [draftName, setDraftName] = useState<string>();
  const [draftDescription, setDraftDescription] = useState<string>();
  const [draftLocked, setDraftLocked] = useState<boolean>();
  const name = draftName ?? flow?.name ?? "";
  const description = draftDescription ?? flow?.description ?? "";
  const locked = draftLocked ?? flow?.locked ?? false;
  const [isSaving, setIsSaving] = useState(false);
  const invalidNames = useMemo(
    () => buildInvalidNameList(flows, flow?.name),
    [flows, flow?.name],
  );
  const disableSave = isSaveDisabled(
    flow,
    invalidNames,
    name,
    description,
    locked,
  );
  const autoSaving = useFlowsManagerStore((state) => state.autoSaving);
  const formRef = useRef<HTMLFormElement>(null);

  useEffect(() => {
    setDraftName(undefined);
    setDraftDescription(undefined);
    setDraftLocked(undefined);
  }, [flow?.id, open]);

  function handleSubmit(event?: React.FormEvent<HTMLFormElement>): void {
    if (event) event.preventDefault();
    if (isReadOnly) return;
    setIsSaving(true);
    if (!flow) return;
    const newFlow = updateFlowWithFormValues(flow, name, description, locked);

    if (autoSaving) {
      const persistSettings = async () => {
        try {
          // Queue behind the editor's saves: a canvas save run alongside a
          // lock change carries the old lock state and the server rejects it.
          if (pendingAutoSave) {
            await pendingAutoSave.enqueue(newFlow, { metadataOnly: true });
          } else {
            await saveFlow(newFlow, { metadataOnly: true });
          }
          setIsSaving(false);
          setSuccessData({ title: t("success.changesSaved") });
          close();
        } catch (error) {
          setIsSaving(false);
          // Never close on a failed save: the form holds the only copy of what was typed.
          handleBlockedSave(error, { announce: true });
        }
      };
      void persistSettings();
    } else {
      setCurrentFlow(newFlow);
      setIsSaving(false);
      close();
    }
  }

  const submitForm = () => {
    formRef.current?.requestSubmit();
  };

  return (
    <Form.Root onSubmit={handleSubmit} ref={formRef}>
      <div className="flex flex-col gap-4">
        <div className="flex flex-col gap-2">
          <EditFlowSettings
            invalidNameList={invalidNames}
            name={name}
            description={description}
            setName={(value) =>
              setDraftName(value === flow?.name ? undefined : value)
            }
            setDescription={(value) =>
              setDraftDescription(
                value === (flow?.description ?? "") ? undefined : value,
              )
            }
            submitForm={submitForm}
            locked={locked}
            setLocked={(value) =>
              setDraftLocked(
                value === (flow?.locked ?? false) ? undefined : value,
              )
            }
            readOnly={isReadOnly}
          />
        </div>
        <div className="flex justify-end gap-2">
          <Button
            variant="outline"
            size="sm"
            data-testid="cancel-flow-settings"
            type="button"
            onClick={() => close()}
          >
            {t("modal.cancelButton")}
          </Button>
          <Form.Submit asChild>
            <Button
              variant="default"
              size="sm"
              data-testid="save-flow-settings"
              loading={isSaving}
              disabled={disableSave || isReadOnly}
              title={isReadOnly ? t("version.readOnly") : undefined}
            >
              {t("modal.saveButton")}
            </Button>
          </Form.Submit>
        </div>
      </div>
    </Form.Root>
  );
};

export default FlowSettingsComponent;
