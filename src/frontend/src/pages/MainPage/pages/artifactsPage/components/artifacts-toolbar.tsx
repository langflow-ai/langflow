import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { ARTIFACT_KIND_ALL, ARTIFACT_KINDS } from "../artifacts-page.constants";

interface ArtifactsToolbarProps {
  search: string;
  kind: string;
  onSearchChange: (value: string) => void;
  onKindChange: (value: string) => void;
}

/** Search box and type filter. Both drive the server query through the URL. */
export const ArtifactsToolbar = ({
  search,
  kind,
  onSearchChange,
  onKindChange,
}: ArtifactsToolbarProps) => {
  const { t } = useTranslation();

  return (
    <div className="flex w-full items-center gap-2 pb-4 xl:w-7/12">
      <div className="relative flex-1">
        <ForwardedIconComponent
          name="Search"
          className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground"
          aria-hidden
        />
        <Input
          className="pl-9"
          placeholder={t("artifacts.searchPlaceholder")}
          aria-label={t("artifacts.searchLabel")}
          data-testid="artifacts-search-input"
          value={search}
          onChange={(event) => onSearchChange(event.target.value)}
        />
      </div>
      <Select value={kind} onValueChange={onKindChange}>
        <SelectTrigger
          className="w-44 shrink-0"
          aria-label={t("artifacts.kindFilterLabel")}
          data-testid="artifacts-kind-filter"
        >
          <SelectValue placeholder={t("artifacts.allKinds")} />
        </SelectTrigger>
        <SelectContent aria-label={t("artifacts.kindFilterLabel")}>
          <SelectItem value={ARTIFACT_KIND_ALL}>
            {t("artifacts.allKinds")}
          </SelectItem>
          {ARTIFACT_KINDS.map((option) => (
            <SelectItem key={option} value={option}>
              {t(`playgroundArtifact.kind.${option}`)}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </div>
  );
};
