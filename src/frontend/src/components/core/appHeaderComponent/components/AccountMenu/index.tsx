import { useContext } from "react";
import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import { DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { DATASTAX_DOCS_URL, DOCS_URL } from "@/constants/constants";
import { AuthContext } from "@/contexts/authContext";
import { useLogout } from "@/controllers/API/queries/auth";
import { CustomAccountMenuCommunityLinks } from "@/customization/components/custom-account-menu-community-links";
import { CustomAccountMenuNavigationItems } from "@/customization/components/custom-account-menu-navigation-items";
import { CustomHeaderMenuItemsTitle } from "@/customization/components/custom-header-menu-items-title";
import { CustomProfileIcon } from "@/customization/components/custom-profile-icon";
import { ENABLE_DATASTAX_LANGFLOW } from "@/customization/feature-flags";
import { useCustomNavigate } from "@/customization/hooks/use-custom-navigate";
import useAuthStore from "@/stores/authStore";
import { useDarkStore } from "@/stores/darkStore";
import { useUtilityStore } from "@/stores/utilityStore";
import { cn, stripReleaseStageFromVersion } from "@/utils/utils";
import {
  HeaderMenu,
  HeaderMenuItemButton,
  HeaderMenuItemLink,
  HeaderMenuItems,
  HeaderMenuToggle,
} from "../HeaderMenu";
import ThemeButtons from "../ThemeButtons";

/**
 * ``header``: the compact avatar toggle in the top-right of the app header.
 * ``sidebar``: avatar + name at the foot of the app sidebar, opening upward.
 */
export const AccountMenu = ({
  variant = "header",
}: {
  variant?: "header" | "sidebar";
}) => {
  const { t } = useTranslation();
  const version = useDarkStore((state) => state.version);
  const latestVersion = useDarkStore((state) => state.latestVersion);
  const navigate = useCustomNavigate();
  const { mutate: mutationLogout } = useLogout();
  const hideLogoutButton = useUtilityStore((state) => state.hideLogoutButton);
  const autoLogin = useAuthStore((state) => state.autoLogin);
  const { userData } = useContext(AuthContext);

  const handleLogout = () => {
    mutationLogout();
  };

  const isLatestVersion = (() => {
    if (!version || !latestVersion) return false;

    const currentBaseVersion = stripReleaseStageFromVersion(version);
    const latestBaseVersion = stripReleaseStageFromVersion(latestVersion);

    return currentBaseVersion === latestBaseVersion;
  })();

  const isSidebar = variant === "sidebar";

  return (
    <HeaderMenu>
      {isSidebar ? (
        <DropdownMenuTrigger
          className="flex w-full items-center gap-2.5 rounded-lg px-2 py-1.5 text-left transition-colors hover:bg-muted focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring data-[state=open]:bg-muted"
          data-testid="user_menu_button"
          id="user_menu_button"
        >
          <div
            className="h-7 w-7 shrink-0 overflow-hidden rounded-full"
            data-testid="user-profile-settings"
          >
            <CustomProfileIcon />
          </div>
          <div className="min-w-0 flex-1">
            <p className="truncate text-sm font-medium">
              {userData?.username ?? t("account.profile")}
            </p>
            <p className="truncate text-xs text-muted-foreground">
              Langflow {version}
            </p>
          </div>
          <ForwardedIconComponent
            name="ChevronsUpDown"
            className="h-3.5 w-3.5 shrink-0 text-muted-foreground"
          />
        </DropdownMenuTrigger>
      ) : (
        <HeaderMenuToggle>
          <div
            className="h-6 w-6 rounded-lg focus-visible:outline-0"
            data-testid="user-profile-settings"
          >
            <CustomProfileIcon />
          </div>
        </HeaderMenuToggle>
      )}
      <HeaderMenuItems
        position={isSidebar ? "left" : "right"}
        classNameSize="w-[272px]"
        side={isSidebar ? "top" : undefined}
      >
        <div className="divide-y divide-foreground/10">
          <CustomHeaderMenuItemsTitle />
          <div>
            <div className="h-[44px] items-center px-4 pt-3">
              <div className="flex items-center justify-between">
                <span
                  data-testid="menu_version_button"
                  id="menu_version_button"
                  className="text-sm"
                >
                  {t("account.version")}
                </span>
                <div
                  className={cn(
                    "float-right text-xs",
                    isLatestVersion && "text-accent-emerald-foreground",
                    !isLatestVersion && "text-accent-amber-foreground",
                  )}
                >
                  {version}{" "}
                  {isLatestVersion
                    ? t("account.latest")
                    : t("account.updateAvailable")}
                </div>
              </div>
            </div>
          </div>

          <div>
            <CustomAccountMenuNavigationItems
              onNavigate={(path) => navigate(path)}
            />
            <HeaderMenuItemLink
              newPage
              href={ENABLE_DATASTAX_LANGFLOW ? DATASTAX_DOCS_URL : DOCS_URL}
            >
              <span data-testid="menu_docs_button" id="menu_docs_button">
                {t("account.docs")}
              </span>
            </HeaderMenuItemLink>
          </div>

          <CustomAccountMenuCommunityLinks />

          <div className="flex items-center justify-between px-4 py-[6.5px] text-sm">
            <span className="">{t("account.theme")}</span>
            <div className="relative top-[1px] float-right">
              <ThemeButtons />
            </div>
          </div>

          {!autoLogin && !hideLogoutButton && (
            <div>
              <HeaderMenuItemButton onClick={handleLogout} icon="log-out">
                {t("account.logout")}
              </HeaderMenuItemButton>
            </div>
          )}
        </div>
      </HeaderMenuItems>
    </HeaderMenu>
  );
};
