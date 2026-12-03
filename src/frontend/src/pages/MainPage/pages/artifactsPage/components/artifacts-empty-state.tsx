import { useTranslation } from "react-i18next";

/**
 * Two different nothings: an account with no artifacts at all gets the
 * invitation, anything else — a filter that matched none, a page past the end
 * — gets told the list is empty here. Telling someone with 200 artifacts that
 * they have none is how a search reads as a data loss, so the invitation is
 * keyed on the account being empty rather than on the absence of a filter.
 */
export const ArtifactsEmptyState = ({
  isAccountEmpty,
}: {
  isAccountEmpty: boolean;
}) => {
  const { t } = useTranslation();

  return (
    <div
      className="flex h-full w-full flex-col items-center justify-center gap-2 py-16"
      data-testid="artifacts-empty-state"
    >
      <h3 className="text-2xl font-semibold">
        {isAccountEmpty ? t("artifacts.emptyTitle") : t("artifacts.noMatches")}
      </h3>
      <p className="text-center text-lg text-secondary-foreground">
        {isAccountEmpty
          ? t("artifacts.emptyDescription")
          : t("artifacts.noMatchesDescription")}
      </p>
    </div>
  );
};
