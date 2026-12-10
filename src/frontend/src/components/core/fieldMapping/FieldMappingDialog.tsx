import {
  type ReactNode,
  useCallback,
  useEffect,
  useId,
  useMemo,
  useState,
} from "react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { track } from "@/customization/utils/analytics";
import {
  type FieldMappingRequest,
  useFieldMappingStore,
} from "@/stores/fieldMappingStore";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import type {
  AllNodeType,
  EdgeType,
  FieldMappingOnMissing,
} from "@/types/flow";
import {
  createFieldMapping,
  type FieldPath,
  formatFieldPath,
  getLatestOutputSample,
  parseFieldPath,
  withFieldMapping,
} from "@/utils/field-mapping";
import FieldMappingPicker from "./FieldMappingPicker";
import {
  type FieldMappingSource,
  listFieldMappingSources,
  type ResolvedFieldMapping,
  resolveConnectionFieldMapping,
  resolveFieldMappingRequest,
  resolveFieldMappingTarget,
} from "./resolve-field-mapping";

const NONE: never[] = [];

type FieldRequest = Extract<FieldMappingRequest, { mode: "field" }>;
type ConnectionRequest = Exclude<FieldMappingRequest, FieldRequest>;

/**
 * The field picker for one connection or edge, opened by a drop that needs a
 * field, the path chip on an input, an edge's label and menu, or the "Map a
 * field" action on a field without a handle. One instance is mounted on the
 * canvas and follows `useFieldMappingStore`.
 */
export default function FieldMappingDialog() {
  const request = useFieldMappingStore((state) => state.request);
  const closeFieldMapping = useFieldMappingStore(
    (state) => state.closeFieldMapping,
  );
  // While closed, read nothing from the canvas, so dragging a component
  // doesn't re-render the picker.
  const isRequested = request !== null;
  const nodes = useFlowStore((state) => (isRequested ? state.nodes : NONE));
  const edges = useFlowStore((state) => (isRequested ? state.edges : NONE));

  const resolved = useMemo(
    () => resolveFieldMappingRequest(request, nodes, edges),
    [request, nodes, edges],
  );
  const fieldTarget = useMemo(
    () =>
      request?.mode === "field"
        ? resolveFieldMappingTarget(nodes, request.nodeId, request.fieldName)
        : null,
    [request, nodes],
  );
  const isResolved =
    request?.mode === "field" ? fieldTarget !== null : resolved !== null;

  // The edge or field went away while the picker was open, for example by
  // undo or a collaborator's change. Nothing is left to map.
  useEffect(() => {
    if (request && !isResolved) closeFieldMapping();
  }, [request, isResolved, closeFieldMapping]);

  const open = request !== null && isResolved;
  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!next) closeFieldMapping();
      }}
    >
      {open &&
        (request.mode === "field"
          ? fieldTarget && (
              <FieldSourceDialogContent
                // A new request starts a fresh draft.
                key={`field:${request.nodeId}:${request.fieldName}`}
                request={request}
                target={fieldTarget}
                nodes={nodes}
                edges={edges}
                onClose={closeFieldMapping}
              />
            )
          : resolved && (
              <FieldMappingDialogContent
                // A new request starts a fresh draft.
                key={
                  request.mode === "create"
                    ? `create:${request.connection.source}:${request.connection.sourceHandle}:${request.connection.target}:${request.connection.targetHandle}`
                    : `edit:${request.edgeId}`
                }
                request={request}
                resolved={resolved}
                onClose={closeFieldMapping}
              />
            ))}
    </Dialog>
  );
}

/**
 * The picker for a field without a handle: choose the output to read from,
 * then the field. Saving adds the mapped edge, and the field shows a handle
 * for as long as the edge exists.
 */
function FieldSourceDialogContent({
  request,
  target,
  nodes,
  edges,
  onClose,
}: {
  request: FieldRequest;
  target: { targetName: string; fieldLabel: string };
  nodes: AllNodeType[];
  edges: EdgeType[];
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const sources = useMemo(
    () =>
      listFieldMappingSources(nodes, edges, request.nodeId, request.fieldName),
    [nodes, edges, request.nodeId, request.fieldName],
  );
  const [sourceKey, setSourceKey] = useState(() => sources[0]?.key);
  const source =
    sources.find((candidate) => candidate.key === sourceKey) ?? sources[0];
  const connectionRequest = useMemo<ConnectionRequest | null>(
    () => (source ? { mode: "create", connection: source.connection } : null),
    [source],
  );
  const resolved = useMemo(
    () =>
      source ? resolveConnectionFieldMapping(source.connection, nodes) : null,
    [source, nodes],
  );

  if (!connectionRequest || !resolved || !source) {
    return (
      <DialogContent className="max-w-xl" data-testid="field-mapping-dialog">
        <DialogHeader>
          <DialogTitle>{t("fieldMapping.dialog.createTitle")}</DialogTitle>
          <DialogDescription data-testid="field-mapping-no-source">
            {t("fieldMapping.source.none", {
              field: target.fieldLabel,
              target: target.targetName,
            })}
          </DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <Button
            type="button"
            variant="outline"
            onClick={onClose}
            data-testid="field-mapping-cancel"
          >
            {t("fieldMapping.action.close")}
          </Button>
        </DialogFooter>
      </DialogContent>
    );
  }

  return (
    <FieldMappingDialogContent
      request={connectionRequest}
      resolved={resolved}
      onClose={onClose}
      sourcePicker={
        <FieldSourcePicker
          sources={sources}
          value={source.key}
          onChange={setSourceKey}
        />
      }
    />
  );
}

/** The outputs a field without a handle can read from. */
function FieldSourcePicker({
  sources,
  value,
  onChange,
}: {
  sources: FieldMappingSource[];
  value: string;
  onChange: (key: string) => void;
}) {
  const { t } = useTranslation();
  const id = useId();
  return (
    <fieldset className="flex flex-col gap-2">
      <legend id={`${id}-legend`} className="mb-2 text-sm font-medium">
        {t("fieldMapping.source.label")}
      </legend>
      <RadioGroup
        value={value}
        onValueChange={onChange}
        aria-labelledby={`${id}-legend`}
        className="gap-2"
        data-testid="field-mapping-sources"
      >
        {sources.map((source, index) => (
          <div key={source.key} className="flex min-w-0 items-center gap-2">
            <RadioGroupItem
              value={source.key}
              id={`${id}-source-${index}`}
              data-testid={`field-mapping-source-${source.connection.source}`}
            />
            <Label
              htmlFor={`${id}-source-${index}`}
              className="truncate font-normal"
            >
              {t("fieldMapping.source.option", {
                source: source.sourceName,
                output: source.outputLabel,
              })}
            </Label>
          </div>
        ))}
      </RadioGroup>
    </fieldset>
  );
}

function FieldMappingDialogContent({
  request,
  resolved,
  onClose,
  sourcePicker,
}: {
  request: ConnectionRequest;
  resolved: ResolvedFieldMapping;
  onClose: () => void;
  /** Shown above the field picker when the output is chosen here too. */
  sourcePicker?: ReactNode;
}) {
  const { t } = useTranslation();
  const flowPool = useFlowStore((state) => state.flowPool);
  const onConnect = useFlowStore((state) => state.onConnect);
  const setEdges = useFlowStore((state) => state.setEdges);
  const deleteEdge = useFlowStore((state) => state.deleteEdge);
  const takeSnapshot = useFlowsManagerStore((state) => state.takeSnapshot);

  const existing = resolved.mapping;
  const [pathText, setPathText] = useState(() =>
    existing ? formatFieldPath(existing.path) : "",
  );
  const [rootSelected, setRootSelected] = useState(false);
  const [onMissing, setOnMissing] = useState<FieldMappingOnMissing>(() =>
    existing?.onMissing === "default" && resolved.canFallBack
      ? "default"
      : "error",
  );

  const parsed = useMemo(() => parseFieldPath(pathText), [pathText]);
  const sample = useMemo(
    () =>
      getLatestOutputSample(
        flowPool,
        resolved.sourceNodeId,
        resolved.outputName,
      ),
    [flowPool, resolved.sourceNodeId, resolved.outputName],
  );

  const handleSelectPath = useCallback((path: FieldPath) => {
    if (path.length === 0) {
      setRootSelected(true);
      setPathText("");
      return;
    }
    setRootSelected(false);
    setPathText(formatFieldPath(path));
  }, []);
  const handlePathTextChange = useCallback((text: string) => {
    setRootSelected(false);
    setPathText(text);
  }, []);

  const canSave =
    parsed.ok &&
    !rootSelected &&
    (onMissing === "error" || resolved.canFallBack);
  const isEdit = request.mode === "edit";

  const save = () => {
    if (!parsed.ok) return;
    const mapping = createFieldMapping(parsed.path, onMissing);
    takeSnapshot();
    if (request.mode === "create") {
      const { replaceEdgeId } = request;
      if (replaceEdgeId) {
        // A moved edge was kept while the picker was open. Swap it for the
        // mapped edge after the one snapshot, so undo brings it back.
        setEdges((edges) => edges.filter((edge) => edge.id !== replaceEdgeId), {
          autoSave: false,
        });
      }
      onConnect(request.connection, mapping);
      track("New Component Connection Added");
      track("Field Mapping Added");
    } else {
      setEdges((edges) =>
        edges.map((edge) =>
          edge.id === request.edgeId ? withFieldMapping(edge, mapping) : edge,
        ),
      );
      track("Field Mapping Updated");
    }
    onClose();
  };

  const passWholeOutput = () => {
    if (request.mode !== "edit") return;
    takeSnapshot();
    setEdges((edges) =>
      edges.map((edge) =>
        edge.id === request.edgeId ? withFieldMapping(edge, null) : edge,
      ),
    );
    track("Field Mapping Removed");
    onClose();
  };

  const removeConnection = () => {
    if (request.mode !== "edit") return;
    takeSnapshot();
    deleteEdge(request.edgeId);
    onClose();
  };

  return (
    <DialogContent className="max-w-xl" data-testid="field-mapping-dialog">
      <DialogHeader>
        <DialogTitle>
          {existing
            ? t("fieldMapping.dialog.editTitle")
            : t("fieldMapping.dialog.createTitle")}
        </DialogTitle>
        <DialogDescription>
          {t("fieldMapping.dialog.description", {
            output: resolved.outputLabel,
            source: resolved.sourceName,
            field: resolved.fieldLabel,
            target: resolved.targetName,
          })}
        </DialogDescription>
      </DialogHeader>
      <form
        className="flex min-w-0 flex-col gap-4"
        onSubmit={(event) => {
          event.preventDefault();
          if (canSave) save();
        }}
      >
        <div className="flex max-h-[60vh] min-w-0 flex-col gap-4 overflow-y-auto pr-1">
          {sourcePicker}
          <FieldMappingPicker
            sourceName={resolved.sourceName}
            outputLabel={resolved.outputLabel}
            fieldLabel={resolved.fieldLabel}
            sample={sample}
            kinds={resolved.kinds}
            canFallBack={resolved.canFallBack}
            pathText={pathText}
            parsed={parsed}
            rootSelected={rootSelected}
            onPathTextChange={handlePathTextChange}
            onSelectPath={handleSelectPath}
            onMissing={onMissing}
            onOnMissingChange={setOnMissing}
          />
        </div>
        <DialogFooter className="flex-wrap gap-2 sm:justify-between">
          <div className="flex flex-wrap gap-2">
            {isEdit && existing && resolved.typesMatch && (
              <Button
                type="button"
                variant="ghost"
                onClick={passWholeOutput}
                data-testid="field-mapping-use-whole-output"
              >
                {t("fieldMapping.action.wholeOutput")}
              </Button>
            )}
            {isEdit && (
              <Button
                type="button"
                variant="ghost"
                className="text-destructive"
                onClick={removeConnection}
                data-testid="field-mapping-remove-connection"
              >
                {t("fieldMapping.action.disconnect")}
              </Button>
            )}
          </div>
          <div className="flex gap-2">
            <Button
              type="button"
              variant="outline"
              onClick={onClose}
              data-testid="field-mapping-cancel"
            >
              {t("fieldMapping.action.cancel")}
            </Button>
            <Button
              type="submit"
              disabled={!canSave}
              data-testid="field-mapping-save"
            >
              {existing
                ? t("fieldMapping.action.save")
                : t("fieldMapping.action.map")}
            </Button>
          </div>
        </DialogFooter>
      </form>
    </DialogContent>
  );
}
