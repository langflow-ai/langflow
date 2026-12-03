import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import PaginatorComponent from "@/components/common/paginatorComponent";
import { PlaygroundArtifactDialog } from "@/components/core/chatComponents/artifact/playground-artifact-dialog";
import Loading from "@/components/ui/loading";
import { SidebarTrigger } from "@/components/ui/sidebar";
import { useDocumentTitle } from "@/hooks/use-document-title";
import DeleteConfirmationModal from "@/modals/deleteConfirmationModal";
import { ArtifactRenameDialog } from "./components/artifact-rename-dialog";
import { ArtifactsEmptyState } from "./components/artifacts-empty-state";
import { ArtifactsTable } from "./components/artifacts-table";
import { ArtifactsToolbar } from "./components/artifacts-toolbar";
import { useArtifactRowActions } from "./hooks/use-artifact-row-actions";
import { useArtifactsGallery } from "./hooks/use-artifacts-gallery";

/**
 * The artifacts gallery: everything a playground run produced, newest first.
 *
 * All state lives in the two hooks — this component renders what they return
 * and wires the events back. The viewer is the same panel the chat opens,
 * shown in a dialog because a gallery has no column to dock it beside.
 */
export const ArtifactsPage = () => {
  const { t } = useTranslation();
  useDocumentTitle(t("artifacts.pageTitle"));
  const gallery = useArtifactsGallery();
  const actions = useArtifactRowActions();

  const body = (() => {
    if (gallery.isLoading) {
      return (
        <div
          className="flex h-full w-full items-center justify-center py-16"
          role="status"
          aria-label={t("artifacts.loading")}
          data-testid="artifacts-loading"
        >
          <Loading />
        </div>
      );
    }
    if (gallery.isError) {
      return (
        <p
          role="alert"
          className="py-16 text-center text-sm text-muted-foreground"
          data-testid="artifacts-error"
        >
          {t("artifacts.loadFailed")}
        </p>
      );
    }
    if (gallery.rows.length === 0) {
      return <ArtifactsEmptyState isAccountEmpty={gallery.isEmpty} />;
    }
    return (
      <ArtifactsTable
        rows={gallery.rows}
        onOpen={actions.open}
        onRename={actions.requestRename}
        onDelete={actions.requestDelete}
      />
    );
  })();

  return (
    <div
      className="flex h-full w-full flex-col overflow-y-auto"
      data-testid="artifacts-page"
    >
      <div className="flex h-full w-full flex-col xl:container">
        <div className="flex flex-1 flex-col justify-start px-5 pt-10">
          <div
            className="flex items-center pb-4 text-xl font-semibold"
            data-testid="mainpage_title"
          >
            <div className="h-7 w-10 transition-all group-data-[open=true]/sidebar-wrapper:md:w-0 lg:hidden">
              <div className="relative left-0 opacity-100 transition-all group-data-[open=true]/sidebar-wrapper:md:opacity-0">
                <SidebarTrigger>
                  <ForwardedIconComponent
                    name="PanelLeftOpen"
                    aria-hidden="true"
                  />
                </SidebarTrigger>
              </div>
            </div>
            {t("artifacts.pageTitle")}
          </div>

          <ArtifactsToolbar
            search={gallery.filters.searchInput}
            kind={gallery.filters.kind}
            onSearchChange={gallery.filters.setSearch}
            onKindChange={gallery.filters.setKind}
          />

          <div className="flex flex-1 flex-col">{body}</div>

          {gallery.totalPages > 1 && (
            <div className="flex shrink-0 py-4">
              <PaginatorComponent
                pageIndex={gallery.filters.page}
                pageSize={gallery.pageSize}
                totalRowsCount={gallery.total}
                pages={gallery.totalPages}
                paginate={(pageIndex) => gallery.filters.setPage(pageIndex)}
              />
            </div>
          )}
        </div>
      </div>

      <ArtifactRenameDialog
        artifact={actions.renameTarget}
        isRenaming={actions.isRenaming}
        onCancel={actions.cancelRename}
        onSubmit={actions.submitRename}
      />

      <DeleteConfirmationModal
        open={actions.deleteTarget !== null}
        setOpen={(open) => {
          if (!open) actions.cancelDelete();
        }}
        onConfirm={actions.confirmDelete}
        description={t("artifacts.deleteDescription")}
        note={t("artifacts.deleteNote", {
          title: actions.deleteTarget?.title ?? "",
        })}
      />

      <PlaygroundArtifactDialog />
    </div>
  );
};

export default ArtifactsPage;
