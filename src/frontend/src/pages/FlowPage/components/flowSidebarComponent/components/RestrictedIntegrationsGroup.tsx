import { memo, useCallback, useId } from "react";
import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import ShadTooltip from "@/components/common/shadTooltipComponent";
import {
  Disclosure,
  DisclosureContent,
  DisclosureTrigger,
} from "@/components/ui/disclosure";
import { SidebarMenuButton, SidebarMenuItem } from "@/components/ui/sidebar";
import type { RestrictedIntegrationProviderRead } from "@/controllers/API/queries/connections/types";
import type { BundleItemProps } from "../types";

/** The group's key in the sidebar's open-categories list. */
export const RESTRICTED_INTEGRATIONS_GROUP = "restricted_integrations";

interface RestrictedIntegrationsGroupProps
  extends Pick<
    BundleItemProps,
    "openCategories" | "setOpenCategories" | "handleKeyDownInput"
  > {
  providers: readonly RestrictedIntegrationProviderRead[];
}

/**
 * Integrations an administrator turned off, listed after the bundles so a
 * builder can tell a provider that is turned off from one that is not
 * installed. Its components never reach the palette, so an entry names the
 * provider only and cannot be dragged or added.
 */
export const RestrictedIntegrationsGroup = memo(
  ({
    providers,
    openCategories,
    setOpenCategories,
    handleKeyDownInput,
  }: RestrictedIntegrationsGroupProps) => {
    const { t } = useTranslation();
    const isOpen = openCategories.includes(RESTRICTED_INTEGRATIONS_GROUP);

    const handleOpenChange = useCallback(
      (open: boolean) => {
        setOpenCategories((prev: string[]) =>
          open
            ? [...prev, RESTRICTED_INTEGRATIONS_GROUP]
            : prev.filter((name) => name !== RESTRICTED_INTEGRATIONS_GROUP),
        );
      },
      [setOpenCategories],
    );

    if (providers.length === 0) return null;

    return (
      <SidebarMenuItem>
        <Disclosure open={isOpen} onOpenChange={handleOpenChange}>
          <DisclosureTrigger className="group/collapsible">
            <SidebarMenuButton asChild>
              <div
                role="button"
                tabIndex={0}
                onKeyDown={(event) =>
                  handleKeyDownInput(event, RESTRICTED_INTEGRATIONS_GROUP)
                }
                className="user-select-none flex cursor-pointer items-center gap-2"
                data-testid="disclosure-restricted-integrations"
              >
                <ForwardedIconComponent
                  name="ShieldOff"
                  className="h-4 w-4 text-muted-foreground group-aria-expanded/collapsible:text-primary"
                />
                <span className="flex-1 min-w-0 truncate group-aria-expanded/collapsible:font-semibold">
                  {t("sidebar.integration.restrictedGroup")}
                </span>
                <ForwardedIconComponent
                  name="ChevronRight"
                  className="-mr-1 h-4 w-4 text-muted-foreground transition-all group-aria-expanded/collapsible:rotate-90"
                />
              </div>
            </SidebarMenuButton>
          </DisclosureTrigger>
          <DisclosureContent>
            <div className="flex flex-col gap-1 py-1">
              {providers.map((provider) => (
                <RestrictedIntegrationEntry
                  key={provider.provider_id}
                  provider={provider}
                />
              ))}
            </div>
          </DisclosureContent>
        </Disclosure>
      </SidebarMenuItem>
    );
  },
);

RestrictedIntegrationsGroup.displayName = "RestrictedIntegrationsGroup";

const RestrictedIntegrationEntry = ({
  provider,
}: {
  provider: RestrictedIntegrationProviderRead;
}) => {
  const { t } = useTranslation();
  const reasonId = useId();
  const reason = t("sidebar.integration.restricted", {
    provider: provider.display_name,
  });

  // Focusable so a keyboard user can reach the reason: the tooltip opens on
  // focus, and the description is announced with the name. aria-disabled says
  // there is nothing to activate, matching an unavailable component row. The
  // description sits outside the entry so it is not read into the name too.
  return (
    <>
      <ShadTooltip
        content={reason}
        side="right"
        styleClasses="z-50"
        ariaDescribedBy={reasonId}
      >
        <div
          role="button"
          tabIndex={0}
          aria-disabled="true"
          aria-describedby={reasonId}
          className="flex h-8 cursor-not-allowed items-center gap-2 rounded-md bg-accent p-1 px-2 text-placeholder-foreground outline-none ring-ring focus-visible:ring-1"
          data-testid={`restricted-integration-${provider.provider_id}`}
        >
          <ForwardedIconComponent
            name={provider.icon || "Unplug"}
            className="h-[18px] w-[18px] shrink-0"
          />
          <span className="min-w-0 flex-1 truncate text-sm font-normal">
            {provider.display_name}
          </span>
          <ForwardedIconComponent
            name="Lock"
            className="h-3.5 w-3.5 shrink-0"
          />
        </div>
      </ShadTooltip>
      <span id={reasonId} className="sr-only">
        {reason}
      </span>
    </>
  );
};

export default RestrictedIntegrationsGroup;
