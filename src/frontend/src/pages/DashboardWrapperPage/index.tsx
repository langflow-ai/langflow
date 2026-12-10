import { Outlet, useMatches } from "react-router-dom";
import AppHeader from "@/components/core/appHeaderComponent";
import { PermissionsProvider } from "@/contexts/permissionsContext";
import useTheme from "@/customization/hooks/use-custom-theme";
import useFlowStore from "@/stores/flowStore";

export function DashboardWrapperPage() {
  useTheme();
  const currentFlow = useFlowStore((state) => state.currentFlow);
  // Routes that render their own top bar (the app shell) opt out of this one.
  const ownHeader = useMatches().some(
    (match) => (match.handle as { ownHeader?: boolean } | undefined)?.ownHeader,
  );

  return (
    <PermissionsProvider
      resourceType="flow"
      resourceIds={currentFlow?.id ? [currentFlow.id] : []}
      domain={
        currentFlow?.folder_id ? `project:${currentFlow.folder_id}` : undefined
      }
    >
      <div className="flex h-screen w-full flex-col overflow-hidden">
        {!ownHeader && <AppHeader />}
        <div className="flex w-full flex-1 flex-row overflow-hidden">
          <Outlet />
        </div>
      </div>
    </PermissionsProvider>
  );
}
