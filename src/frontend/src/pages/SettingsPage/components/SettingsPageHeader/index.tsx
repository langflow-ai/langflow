import type { ReactNode } from "react";
import { ShellHeader } from "@/components/core/shellHeader";

/**
 * Settings pages carry no visible title: the active item in the sidebar names
 * the page. The heading stays for screen readers (and the page's landmark),
 * and the page's primary action moves to the shell's top bar.
 */
export default function SettingsPageHeader({
  title,
  description,
  children,
}: {
  title: string;
  description: string;
  children?: ReactNode;
}) {
  return (
    <>
      <div className="sr-only">
        <h2 data-testid="settings_menu_header">{title}</h2>
        <p>{description}</p>
      </div>
      {children ? <ShellHeader right={children} /> : null}
    </>
  );
}
