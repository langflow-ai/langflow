import { useCallback, useEffect, useMemo, useState } from "react";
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
import { track } from "@/customization/utils/analytics";
import {
  type FieldMappingRequest,
  useFieldMappingStore,
} from "@/stores/fieldMappingStore";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import type { FieldMappingOnMissing } from "@/types/flow";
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
  type ResolvedFieldMapping,
  resolveFieldMappingRequest,
} from "./resolve-field-mapping";

const NONE: never[] = [];

/**
 * The field picker for one connection or edge, opened by a drop that needs a
 * field, the path chip on an input, or an edge's label and menu. One instance
 * is mounted on the canvas and follows `useFieldMappingStore`.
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

  // The edge or field went away while the picker was open, for example by
  // undo or a collaborator's change. Nothing is left to map.
  useEffect(() => {
    if (request && !resolved) closeFieldMapping();
  }, [request, resolved, closeFieldMapping]);

  const open = request !== null && resolved !== null;
  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!next) closeFieldMapping();
      }}
    >
      {open && (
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
      )}
    </Dialog>
  );
}

function FieldMappingDialogContent({
  request,
  resolved,
  onClose,
}: {
  request: FieldMappingRequest;
  resolved: ResolvedFieldMapping;
  onClose: () => void;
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
        <div className="max-h-[60vh] min-w-0 overflow-y-auto pr-1">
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
