import { useState } from "react";
import { useTranslation } from "react-i18next";
import { useSearchParams } from "react-router-dom";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import { Button } from "@/components/ui/button";
import { useGetFoldersQuery } from "@/controllers/API/queries/folders/use-get-folders";
import { useCustomNavigate } from "@/customization/hooks/use-custom-navigate";
import useAddFlow from "@/hooks/flows/use-add-flow";
import { useDocumentTitle } from "@/hooks/use-document-title";
import { useFlowFromUrl } from "./hooks/use-flow-from-url";

export const FLOW_IMPORT_URL_PARAM = "url";

export default function ImportFlowPage(): JSX.Element {
  const { t } = useTranslation();
  useDocumentTitle(t("importFlow.title"));
  const [searchParams] = useSearchParams();
  const navigate = useCustomNavigate();
  const addFlow = useAddFlow();
  // The destination project comes from the folders query; importing before it
  // settles would make the flow land in a newly created project.
  const { isFetched: isFoldersFetched } = useGetFoldersQuery();
  const { state, retry } = useFlowFromUrl(
    searchParams.get(FLOW_IMPORT_URL_PARAM),
  );
  const [isImporting, setIsImporting] = useState(false);

  const handleImport = () => {
    if (state.status !== "ready" || isImporting) return;
    setIsImporting(true);
    addFlow({ flow: state.flow })
      // Replaces the history entry so Back doesn't import the flow again.
      .then((id) => navigate(`/flow/${id}`, { replace: true }))
      .catch(() => setIsImporting(false));
  };

  const error =
    state.status === "rejected" || state.status === "failed"
      ? state.error
      : null;

  return (
    <main
      className="flex w-full items-center justify-center overflow-auto bg-canvas p-6"
      data-testid="import-flow-page"
      data-import-status={state.status}
    >
      <section
        aria-labelledby="import-flow-title"
        className="flex w-full max-w-[480px] flex-col gap-5 rounded-xl border border-border bg-card p-8 text-foreground"
      >
        <h1 id="import-flow-title" className="text-xl font-semibold">
          {t("importFlow.title")}
        </h1>

        {state.status === "loading" && (
          <p role="status" className="text-sm text-muted-foreground">
            {t("importFlow.loading")}
          </p>
        )}

        {error && (
          <p
            role="alert"
            className="text-sm text-destructive"
            data-testid="import-flow-error"
          >
            {t(`importFlow.error.${error}`)}
          </p>
        )}

        {state.status === "ready" && (
          <>
            <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-2 text-sm">
              <dt className="text-muted-foreground">{t("importFlow.name")}</dt>
              <dd className="break-words" data-testid="import-flow-name">
                {state.flow.name}
              </dd>
              <dt className="text-muted-foreground">
                {t("importFlow.source")}
              </dt>
              <dd className="break-all" data-testid="import-flow-source">
                {state.url.href}
              </dd>
              <dt className="text-muted-foreground">
                {t("importFlow.components")}
              </dt>
              <dd data-testid="import-flow-components">
                {state.flow.data?.nodes.length ?? 0}
              </dd>
            </dl>
            <p className="flex items-start gap-2 rounded-md border border-border bg-muted p-3 text-sm">
              <ForwardedIconComponent
                name="TriangleAlert"
                className="mt-0.5 h-4 w-4 shrink-0"
                aria-hidden="true"
              />
              <span>{t("importFlow.warning")}</span>
            </p>
          </>
        )}

        <div className="flex justify-end gap-3">
          <Button
            variant="outline"
            onClick={() => navigate("/flows", { replace: true })}
            data-testid="import-flow-cancel"
          >
            {t(
              state.status === "rejected"
                ? "importFlow.goToFlows"
                : "importFlow.cancel",
            )}
          </Button>
          {state.status === "failed" && state.error === "unreachable" && (
            <Button onClick={retry} data-testid="import-flow-retry">
              {t("common.retry")}
            </Button>
          )}
          {state.status === "ready" && (
            <Button
              onClick={handleImport}
              loading={isImporting}
              disabled={!isFoldersFetched || isImporting}
              data-testid="import-flow-confirm"
            >
              {t("importFlow.confirm")}
            </Button>
          )}
        </div>
      </section>
    </main>
  );
}
