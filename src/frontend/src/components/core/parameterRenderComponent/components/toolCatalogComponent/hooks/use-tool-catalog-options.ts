import { useMemo } from "react";
import { useTranslation } from "react-i18next";
import {
  ENABLE_INTEGRATIONS,
  ENABLE_KNOWLEDGE_BASES,
  ENABLE_TRIGGERS,
} from "@/customization/feature-flags";
import { applyFeatureFlagFilters } from "@/pages/FlowPage/components/flowSidebarComponent/helpers/apply-feature-flag-filters";
import { useTypesStore } from "@/stores/typesStore";
import { SIDEBAR_BUNDLES, SIDEBAR_CATEGORIES } from "@/utils/styleUtils";
import { isCatalogCandidate } from "../helpers/validation";
import type { CatalogOptionGroup } from "../tool-catalog.types";

/**
 * Tool-capable palette components grouped by sidebar category, in sidebar
 * order. The palette (`/api/v1/all`) is already filtered by the user's
 * policies; the feature-flag filter is the sidebar's own.
 */
export function useToolCatalogOptions(wiredTypes: ReadonlySet<string>): {
  groups: CatalogOptionGroup[];
  isLoading: boolean;
} {
  const { t } = useTranslation();
  const rawData = useTypesStore((state) => state.data);

  const groups = useMemo(() => {
    const data = applyFeatureFlagFilters(rawData, {
      enableKnowledgeBases: ENABLE_KNOWLEDGE_BASES,
      enableIntegrations: ENABLE_INTEGRATIONS,
      enableTriggers: ENABLE_TRIGGERS,
    });
    const sidebarSections = [
      ...SIDEBAR_CATEGORIES.map((c) => ({
        name: c.name,
        label: t(c.display_name),
      })),
      ...SIDEBAR_BUNDLES.map((b) => ({ name: b.name, label: b.display_name })),
    ];
    const seen = new Set<string>();
    return sidebarSections.flatMap(({ name: category, label }) => {
      const options = Object.entries(data[category] ?? {})
        .filter(
          ([componentType, component]) =>
            !seen.has(componentType) &&
            isCatalogCandidate(category, componentType, component),
        )
        .map(([componentType, component]) => {
          seen.add(componentType);
          return {
            componentType,
            category,
            component,
            isWired: wiredTypes.has(componentType),
          };
        })
        .sort((a, b) =>
          a.component.display_name.localeCompare(b.component.display_name),
        );
      return options.length > 0 ? [{ category, label, options }] : [];
    });
  }, [rawData, wiredTypes, t]);

  return { groups, isLoading: Object.keys(rawData).length === 0 };
}
