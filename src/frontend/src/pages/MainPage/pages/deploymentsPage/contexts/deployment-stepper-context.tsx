import {
  createContext,
  type Dispatch,
  type ReactNode,
  type SetStateAction,
  useCallback,
  useContext,
  useMemo,
  useState,
} from "react";
import type { ProviderAccountCreateRequest } from "@/controllers/API/queries/deployment-provider-accounts/use-post-provider-account";
import type { DeploymentUpdateRequest } from "@/controllers/API/queries/deployments/use-patch-deployment";
import type {
  DeploymentCreateRequest,
  FlyDeploymentCreateRequest,
} from "@/controllers/API/queries/deployments/use-post-deployment";
import { type StepperStepConfig, useStepperState } from "@/modals/stepperModal";
import {
  buildDeploymentPayload as buildDeploymentPayloadValue,
  buildDeploymentUpdatePayload as buildDeploymentUpdatePayloadValue,
  buildFlyDeploymentPayload as buildFlyDeploymentPayloadValue,
  buildFlyDeploymentUpdatePayload as buildFlyDeploymentUpdatePayloadValue,
  buildProviderAccountPayload as buildProviderAccountPayloadValue,
} from "../helpers/deployment-payload-builders";
import { normalizeSelectedFlowVersions } from "../helpers/version-scope";
import type {
  ConnectionItem,
  Deployment,
  DeploymentProvider,
  DeploymentType,
  ProviderAccount,
  ProviderCredentials,
  SelectedFlowVersion,
} from "../types";
import {
  getDeploymentDisplayName,
  getSelectedFlowVersionKey,
  isFlyDeploymentTarget,
} from "../types";

interface DeploymentStepperInitialState {
  projectId?: string;
  selectedVersionByFlow?: Map<string, SelectedFlowVersion>;
  initialFlowId?: string;
  initialProvider?: DeploymentProvider;
  initialInstance?: ProviderAccount;
  initialStep?: number;
  /** When provided, the stepper opens in edit mode. */
  editingDeployment?: Deployment;
  /** Pre-populated initial LLM from provider (edit mode). */
  initialLlm?: string;
  /** Pre-populated tool names from provider (edit mode). Key = attachment key. */
  initialToolNameByFlow?: Map<string, string>;
  /** Pre-populated connection assignments from provider (edit mode). Key = attachment key. */
  initialConnectionsByFlow?: Map<string, string[]>;
}

interface SelectFlowVersionParams {
  flowId: string;
  flowName: string;
  versionId: string;
  versionTag: string;
  wxoEligibilityIssue?: SelectedFlowVersion["wxoEligibilityIssue"];
}

interface DeploymentStepperContextType {
  // Mode
  isEditMode: boolean;
  editingDeployment: Deployment | null;

  // Navigation
  currentStep: number;
  totalSteps: number;
  minStep: number;
  canGoNext: boolean;
  handleNext: () => void;
  handleBack: () => void;

  // Step 1: Provider (create mode only)
  selectedProvider: DeploymentProvider | null;
  setSelectedProvider: (provider: DeploymentProvider) => void;
  selectedInstance: ProviderAccount | null;
  setSelectedInstance: (instance: ProviderAccount | null) => void;
  credentials: ProviderCredentials;
  setCredentials: (credentials: ProviderCredentials) => void;

  // Step 2: Type
  deploymentType: DeploymentType;
  setDeploymentType: (type: DeploymentType) => void;
  deploymentName: string;
  setDeploymentName: (name: string) => void;
  isDeploymentNameValid: boolean;
  hasDeploymentNameFormatError: boolean;
  deploymentDescription: string;
  /** Fly.io only: region code for a new deployment. Blank means the default. */
  flyRegion: string;
  setFlyRegion: (region: string) => void;
  setDeploymentDescription: (description: string) => void;
  selectedLlm: string;
  setSelectedLlm: (llm: string) => void;

  // Step 3: Attach Flows
  initialFlowId: string | null;
  connections: ConnectionItem[];
  setConnections: Dispatch<SetStateAction<ConnectionItem[]>>;
  selectedVersionByFlow: Map<string, SelectedFlowVersion>;
  handleSelectVersion: (params: SelectFlowVersionParams) => void;
  attachedConnectionByFlow: Map<string, string[]>;
  setAttachedConnectionByFlow: Dispatch<SetStateAction<Map<string, string[]>>>;
  /** User-provided tool names per attached version. Key = attachment key. */
  toolNameByFlow: Map<string, string>;
  setToolNameByFlow: Dispatch<SetStateAction<Map<string, string>>>;
  /** Original tool names from provider before this edit session (edit mode). Key = attachment key. */
  initialToolNameByFlow: Map<string, string>;
  /** Attachment keys that were already attached before this edit session (edit mode). */
  preExistingFlowIds: Set<string>;
  /** Attachment keys that were originally attached but the user chose to detach (edit mode). */
  removedFlowIds: Set<string>;
  handleRemoveAttachedFlow: (attachmentKey: string) => void;
  handleUndoRemoveFlow: (attachmentKey: string) => void;

  // Tool name validation
  hasToolNameErrors: boolean;
  setHasToolNameErrors: Dispatch<SetStateAction<boolean>>;

  // Deploy / Update
  needsProviderAccountCreation: boolean;
  buildProviderAccountPayload: () => ProviderAccountCreateRequest | null;
  /** True when the deployment is being created on Fly.io. */
  isFlyProvider: boolean;
  buildDeploymentPayload: (providerId: string) => DeploymentCreateRequest;
  buildFlyDeploymentPayload: (providerId: string) => FlyDeploymentCreateRequest;
  buildDeploymentUpdatePayload: () => DeploymentUpdateRequest;
  buildFlyDeploymentUpdatePayload: () => DeploymentUpdateRequest;
}

const DeploymentStepperContext =
  createContext<DeploymentStepperContextType | null>(null);

export function DeploymentStepperProvider({
  children,
  initialState,
}: {
  children: ReactNode;
  initialState?: DeploymentStepperInitialState;
}) {
  const editingDeployment = initialState?.editingDeployment ?? null;
  const isEditMode = editingDeployment !== null;

  const minStep = initialState?.initialStep ?? 1;

  const [selectedProvider, setSelectedProviderState] =
    useState<DeploymentProvider | null>(initialState?.initialProvider ?? null);
  const [selectedInstance, setSelectedInstance] =
    useState<ProviderAccount | null>(initialState?.initialInstance ?? null);
  const [credentials, setCredentials] = useState<ProviderCredentials>({
    name: "",
    provider_key: "",
    url: "",
    api_key: "",
  });

  // Pre-fill from editing deployment when in edit mode.
  const [deploymentType, setDeploymentType] = useState<DeploymentType>(
    editingDeployment?.type ?? "agent",
  );
  const [deploymentName, setDeploymentName] = useState(
    getDeploymentDisplayName(editingDeployment),
  );
  const [deploymentDescription, setDeploymentDescription] = useState(
    editingDeployment?.description ?? "",
  );
  const [flyRegion, setFlyRegion] = useState("");
  const [selectedLlm, setSelectedLlm] = useState(
    initialState?.initialLlm ?? "",
  );

  const normalizedInitialVersions = useMemo(
    () => normalizeSelectedFlowVersions(initialState?.selectedVersionByFlow),
    [initialState?.selectedVersionByFlow],
  );
  const normalizedInitialToolNames = useMemo(
    () => initialState?.initialToolNameByFlow ?? new Map<string, string>(),
    [initialState?.initialToolNameByFlow],
  );
  const normalizedInitialConnections = useMemo(
    () => initialState?.initialConnectionsByFlow ?? new Map<string, string[]>(),
    [initialState?.initialConnectionsByFlow],
  );

  const [selectedVersionByFlow, setSelectedVersionByFlow] = useState<
    Map<string, SelectedFlowVersion>
  >(normalizedInitialVersions);
  const [connections, setConnections] = useState<ConnectionItem[]>([]);
  const [toolNameByFlow, setToolNameByFlow] = useState<Map<string, string>>(
    normalizedInitialToolNames,
  );
  const [attachedConnectionByFlow, setAttachedConnectionByFlow] = useState<
    Map<string, string[]>
  >(normalizedInitialConnections);

  const [hasToolNameErrors, setHasToolNameErrors] = useState(false);
  const trimmedDeploymentName = deploymentName.trim();
  const hasDeploymentNameFormatError =
    deploymentName !== "" && trimmedDeploymentName === "";
  const isDeploymentNameValid = trimmedDeploymentName !== "";

  // Edit mode: track which pre-existing flows the user wants to detach.
  const [removedFlowIds, setRemovedFlowIds] = useState<Set<string>>(new Set());
  // Cache removed flow data so undo can restore it.
  const initialVersionByFlow = normalizedInitialVersions;
  const preExistingFlowIds = useMemo(
    () =>
      isEditMode ? new Set(initialVersionByFlow.keys()) : new Set<string>(),
    [isEditMode, initialVersionByFlow],
  );
  const initialToolNameByFlow = normalizedInitialToolNames;
  const initialConnectionsByFlow = normalizedInitialConnections;

  const handleRemoveAttachedFlow = useCallback(
    (attachmentKeyOrFlowId: string) => {
      const resolvedKey = selectedVersionByFlow.has(attachmentKeyOrFlowId)
        ? attachmentKeyOrFlowId
        : Array.from(selectedVersionByFlow.values()).find(
            (entry) => entry.flowId === attachmentKeyOrFlowId,
          )?.key;
      if (!resolvedKey) return;
      if (preExistingFlowIds.has(resolvedKey)) {
        setRemovedFlowIds(
          (prev) => new Set([...Array.from(prev), resolvedKey]),
        );
        return;
      }
      setSelectedVersionByFlow((prev) => {
        const next = new Map(prev);
        next.delete(resolvedKey);
        return next;
      });
      setToolNameByFlow((prev) => {
        const next = new Map(prev);
        next.delete(resolvedKey);
        return next;
      });
      setAttachedConnectionByFlow((prev) => {
        const next = new Map(prev);
        next.delete(resolvedKey);
        return next;
      });
    },
    [preExistingFlowIds, selectedVersionByFlow],
  );

  const isFlyProvider = isFlyDeploymentTarget(
    selectedProvider,
    selectedInstance,
  );

  const handleUndoRemoveFlow = useCallback(
    (attachmentKey: string) => {
      setRemovedFlowIds((prev) => {
        const next = new Set(prev);
        next.delete(attachmentKey);
        return next;
      });
      if (!isFlyProvider) return;
      // Fly.io serves one version of a flow: restoring this one drops the
      // version that was picked to replace it.
      const restored = selectedVersionByFlow.get(attachmentKey);
      if (!restored) return;
      setSelectedVersionByFlow((prev) => {
        const next = new Map(prev);
        for (const entry of Array.from(prev.values())) {
          if (
            entry.flowId === restored.flowId &&
            entry.key !== attachmentKey &&
            !preExistingFlowIds.has(entry.key)
          ) {
            next.delete(entry.key);
          }
        }
        return next;
      });
    },
    [isFlyProvider, preExistingFlowIds, selectedVersionByFlow],
  );

  // Fly.io needs a token only; watsonx Orchestrate also needs its instance URL.
  const hasValidCredentials =
    credentials.name.trim() !== "" &&
    credentials.api_key.trim() !== "" &&
    (isFlyProvider || credentials.url.trim() !== "");

  // Navigation runs on the shared stepper primitive. Conditional steps are
  // the computed-list model: edit mode omits the Provider step entirely
  // (3 steps: Type → Attach → Review), so no index shifting is needed.
  // Each advancing step carries its own gate as `canNext`, so the shared
  // primitive's `canGoNext`/`next()` are the single source of navigation truth.
  // Review has no `canNext`: it is the last step and its primary action is
  // Deploy, gated separately below by tool-name validity.
  const steps = useMemo<StepperStepConfig[]>(() => {
    const provider: StepperStepConfig = {
      id: "provider",
      canNext: () =>
        selectedProvider !== null &&
        (selectedInstance !== null || hasValidCredentials),
    };
    const type: StepperStepConfig = {
      id: "type",
      canNext: () =>
        isDeploymentNameValid && (isFlyProvider || selectedLlm.trim() !== ""),
    };
    const flows: StepperStepConfig = {
      id: "flows",
      // In edit mode, user can proceed without new attachments (may just change desc/LLM).
      canNext: () => isEditMode || selectedVersionByFlow.size > 0,
    };
    const review: StepperStepConfig = { id: "review" };
    return isEditMode ? [type, flows, review] : [provider, type, flows, review];
  }, [
    isEditMode,
    selectedProvider,
    selectedInstance,
    hasValidCredentials,
    isDeploymentNameValid,
    isFlyProvider,
    selectedLlm,
    selectedVersionByFlow,
  ]);

  const stepper = useStepperState({ steps, initialStep: minStep, minStep });
  const { currentStep, totalSteps } = stepper;

  // Intermediate steps advance through the primitive's per-step gate; the Review
  // step deploys instead, so its primary-button gate is tool-name validity.
  const canGoNext = stepper.isLastStep ? !hasToolNameErrors : stepper.canGoNext;

  // `stepper.next` is stable except when canGoNext/currentStep change, replacing
  // the previous whole-`stepper` dependency that churned on every transition.
  const handleNext = stepper.next;
  const handleBack = stepper.back;

  const setSelectedProvider = useCallback((provider: DeploymentProvider) => {
    setSelectedProviderState(provider);
    setSelectedInstance(null);
    setCredentials({
      name: "",
      provider_key: "",
      url: "",
      api_key: "",
    });
  }, []);

  const handleSelectVersion = useCallback(
    ({
      flowId,
      flowName,
      versionId,
      versionTag,
      wxoEligibilityIssue,
    }: SelectFlowVersionParams) => {
      const key = getSelectedFlowVersionKey(flowId, versionId);
      if (isFlyProvider) {
        // A Fly.io deployment serves one version of a flow, so picking a
        // version replaces the one that was attached before.
        const replaced = Array.from(selectedVersionByFlow.values())
          .filter((entry) => entry.flowId === flowId && entry.key !== key)
          .map((entry) => entry.key);
        setRemovedFlowIds((prev) => {
          const next = new Set(prev);
          next.delete(key);
          for (const other of replaced) {
            if (preExistingFlowIds.has(other)) next.add(other);
          }
          return next;
        });
        setSelectedVersionByFlow((prev) => {
          const next = new Map(prev);
          for (const other of replaced) {
            if (!preExistingFlowIds.has(other)) next.delete(other);
          }
          next.set(key, { key, flowId, flowName, versionId, versionTag });
          return next;
        });
        return;
      }
      setSelectedVersionByFlow((prev) => {
        const next = new Map(prev);
        next.set(key, {
          key,
          flowId,
          flowName,
          versionId,
          versionTag,
          wxoEligibilityIssue,
        });
        return next;
      });
    },
    [isFlyProvider, preExistingFlowIds, selectedVersionByFlow],
  );

  const needsProviderAccountCreation =
    selectedInstance === null && hasValidCredentials;

  const buildProviderAccountPayload = useCallback(
    () =>
      buildProviderAccountPayloadValue({
        credentials,
        hasValidCredentials,
        providerType: selectedProvider?.type,
      }),
    [credentials, hasValidCredentials, selectedProvider],
  );

  const buildDeploymentPayload = useCallback(
    (providerId: string): DeploymentCreateRequest =>
      buildDeploymentPayloadValue({
        attachedConnectionByFlow,
        connections,
        deploymentDescription,
        deploymentName,
        deploymentType,
        isDeploymentNameValid,
        projectId: initialState?.projectId,
        providerId,
        removedFlowIds,
        selectedLlm,
        selectedVersionByFlow,
        toolNameByFlow,
      }),
    [
      attachedConnectionByFlow,
      connections,
      deploymentDescription,
      deploymentName,
      deploymentType,
      initialState?.projectId,
      isDeploymentNameValid,
      removedFlowIds,
      selectedLlm,
      selectedVersionByFlow,
      toolNameByFlow,
    ],
  );

  const buildFlyDeploymentPayload = useCallback(
    (providerId: string): FlyDeploymentCreateRequest =>
      buildFlyDeploymentPayloadValue({
        deploymentDescription,
        deploymentName,
        deploymentType,
        isDeploymentNameValid,
        projectId: initialState?.projectId,
        providerId,
        region: flyRegion,
        removedFlowIds,
        selectedVersionByFlow,
      }),
    [
      deploymentDescription,
      deploymentName,
      deploymentType,
      flyRegion,
      initialState?.projectId,
      isDeploymentNameValid,
      removedFlowIds,
      selectedVersionByFlow,
    ],
  );

  const buildFlyDeploymentUpdatePayload =
    useCallback((): DeploymentUpdateRequest => {
      return buildFlyDeploymentUpdatePayloadValue({
        deploymentDescription,
        deploymentName,
        editingDeployment,
        initialVersionByFlow,
        isDeploymentNameValid,
        removedFlowIds,
        selectedVersionByFlow,
      });
    }, [
      deploymentDescription,
      deploymentName,
      editingDeployment,
      initialVersionByFlow,
      isDeploymentNameValid,
      removedFlowIds,
      selectedVersionByFlow,
    ]);

  const buildDeploymentUpdatePayload =
    useCallback((): DeploymentUpdateRequest => {
      return buildDeploymentUpdatePayloadValue({
        attachedConnectionByFlow,
        connections,
        deploymentDescription,
        deploymentName,
        editingDeployment,
        initialLlm: initialState?.initialLlm ?? "",
        initialConnectionsByFlow,
        initialToolNameByFlow,
        initialVersionByFlow,
        isDeploymentNameValid,
        removedFlowIds,
        selectedLlm,
        selectedVersionByFlow,
        toolNameByFlow,
      });
    }, [
      attachedConnectionByFlow,
      connections,
      deploymentDescription,
      deploymentName,
      editingDeployment,
      initialConnectionsByFlow,
      initialToolNameByFlow,
      initialVersionByFlow,
      isDeploymentNameValid,
      removedFlowIds,
      selectedLlm,
      selectedVersionByFlow,
      toolNameByFlow,
    ]);

  const value = useMemo<DeploymentStepperContextType>(
    () => ({
      isEditMode,
      editingDeployment,
      currentStep,
      totalSteps,
      minStep,
      canGoNext,
      handleNext,
      handleBack,
      selectedProvider,
      setSelectedProvider,
      selectedInstance,
      setSelectedInstance,
      credentials,
      setCredentials,
      deploymentType,
      setDeploymentType,
      deploymentName,
      setDeploymentName,
      isDeploymentNameValid,
      hasDeploymentNameFormatError,
      deploymentDescription,
      setDeploymentDescription,
      flyRegion,
      setFlyRegion,
      selectedLlm,
      setSelectedLlm,
      initialFlowId: initialState?.initialFlowId ?? null,
      connections,
      setConnections,
      selectedVersionByFlow,
      handleSelectVersion,
      toolNameByFlow,
      setToolNameByFlow,
      initialToolNameByFlow,
      attachedConnectionByFlow,
      setAttachedConnectionByFlow,
      preExistingFlowIds,
      removedFlowIds,
      handleRemoveAttachedFlow,
      handleUndoRemoveFlow,
      hasToolNameErrors,
      setHasToolNameErrors,
      needsProviderAccountCreation,
      isFlyProvider,
      buildProviderAccountPayload,
      buildDeploymentPayload,
      buildFlyDeploymentPayload,
      buildDeploymentUpdatePayload,
      buildFlyDeploymentUpdatePayload,
    }),
    [
      isEditMode,
      editingDeployment,
      currentStep,
      totalSteps,
      minStep,
      canGoNext,
      handleNext,
      handleBack,
      selectedProvider,
      setSelectedProvider,
      selectedInstance,
      credentials,
      deploymentType,
      deploymentName,
      isDeploymentNameValid,
      hasDeploymentNameFormatError,
      deploymentDescription,
      flyRegion,
      selectedLlm,
      connections,
      selectedVersionByFlow,
      handleSelectVersion,
      toolNameByFlow,
      initialToolNameByFlow,
      attachedConnectionByFlow,
      preExistingFlowIds,
      removedFlowIds,
      handleRemoveAttachedFlow,
      handleUndoRemoveFlow,
      hasToolNameErrors,
      needsProviderAccountCreation,
      isFlyProvider,
      buildProviderAccountPayload,
      buildDeploymentPayload,
      buildFlyDeploymentPayload,
      buildDeploymentUpdatePayload,
      buildFlyDeploymentUpdatePayload,
    ],
  );

  return (
    <DeploymentStepperContext.Provider value={value}>
      {children}
    </DeploymentStepperContext.Provider>
  );
}

export function useDeploymentStepper() {
  const context = useContext(DeploymentStepperContext);
  if (!context) {
    throw new Error(
      "useDeploymentStepper must be used within a DeploymentStepperProvider",
    );
  }
  return context;
}
