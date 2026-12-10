import type { ReactNode } from "react";
import { PAGE_CONTAINER } from "@/components/core/shellHeader";
import type { SettingsSidebarItem } from "@/pages/SettingsPage/use-settings-sidebar-items";

export interface CustomSettingsPageFrameProps {
  children: ReactNode;
  description: string;
  items: SettingsSidebarItem[];
  title: string;
}

/**
 * Settings render inside the app shell: the settings menu is the shell's
 * sidebar, so this frame only provides the scrolling content column, aligned
 * with every other shell page. ``title``/``description``/``items`` stay in the
 * contract for custom frames that want their own chrome.
 */
export default function CustomSettingsPageFrame({
  children,
}: CustomSettingsPageFrameProps) {
  return (
    <main
      data-testid="settings-content-scroll"
      className="flex min-h-0 min-w-0 flex-1 overflow-y-auto overflow-x-clip"
    >
      <div className={PAGE_CONTAINER}>{children}</div>
    </main>
  );
}
