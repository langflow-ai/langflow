import { useTranslation } from "react-i18next";
import { Outlet, useLocation } from "react-router-dom";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import NotificationsButton from "@/components/core/appHeaderComponent/components/NotificationsButton";
import AppSidebar from "@/components/core/appSidebar";
import {
  ShellHeaderProvider,
  useShellHeaderSlots,
} from "@/components/core/shellHeader";
import { SidebarProvider, SidebarTrigger } from "@/components/ui/sidebar";
import { useGetRefreshFlowsQuery } from "@/controllers/API/queries/flows/use-get-refresh-flows-query";
import { useGetFoldersQuery } from "@/controllers/API/queries/folders/use-get-folders";

// Asset pages still carry their own sidebar trigger in their page header.
const PAGES_WITH_OWN_TRIGGER = /\/assets(\/|$)/;

/**
 * Full-height sidebar + a borderless top bar, chat-app style. Pages fill the
 * top bar's left slot (tabs) and right slot (search, create) via <ShellHeader>.
 * Used by every top-level page except settings and the canvas.
 */
export default function AppShell() {
  const { t } = useTranslation();
  const { pathname } = useLocation();
  const { slots, setLeft, setRight } = useShellHeaderSlots();
  const showTrigger = !PAGES_WITH_OWN_TRIGGER.test(pathname);

  // The global header's flow menu is what loads projects and the flows list
  // for every page under it. The shell replaces that header, so it takes over
  // the same two queries (same keys, so the canvas header shares the cache).
  const { isFetched: foldersFetched } = useGetFoldersQuery();
  useGetRefreshFlowsQuery(
    { get_all: true, header_flows: true },
    { enabled: foldersFetched },
  );

  return (
    <ShellHeaderProvider value={slots}>
      <SidebarProvider width="260px">
        <AppSidebar />
        <main className="flex h-full min-w-0 flex-1 flex-col overflow-hidden">
          <header
            className="flex h-14 shrink-0 items-center justify-between gap-3 px-4"
            data-testid="shell-top-bar"
          >
            <div className="flex min-w-0 items-center gap-2">
              {showTrigger && (
                <div className="lg:hidden">
                  <SidebarTrigger aria-label={t("shell.openSidebar")}>
                    <ForwardedIconComponent
                      name="PanelLeftOpen"
                      aria-hidden="true"
                    />
                  </SidebarTrigger>
                </div>
              )}
              <div ref={setLeft} className="flex min-w-0 items-center gap-2" />
            </div>
            <div className="flex shrink-0 items-center gap-2">
              <div ref={setRight} className="flex items-center gap-2" />
              <NotificationsButton />
            </div>
          </header>
          <div className="flex min-h-0 flex-1 overflow-hidden">
            <Outlet />
          </div>
        </main>
      </SidebarProvider>
    </ShellHeaderProvider>
  );
}
