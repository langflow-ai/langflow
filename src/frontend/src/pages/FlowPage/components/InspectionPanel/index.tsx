import { Panel } from "@xyflow/react";
import { AnimatePresence, motion } from "framer-motion";
import { memo } from "react";
import { useTranslation } from "react-i18next";
import { Separator } from "@/components/ui/separator";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  type InspectionPanelTab,
  useRunInspectionStore,
} from "@/stores/runInspectionStore";
import type { AllNodeType } from "@/types/flow";
import { cn } from "@/utils/utils";
import InspectionPanelFields from "./components/InspectionPanelFields";
import InspectionPanelHeader from "./components/InspectionPanelHeader";
import RunDataTab from "./components/RunData/RunDataTab";

interface InspectionPanelProps {
  selectedNode: AllNodeType | null;
  /**
   * The canvas cannot be edited: it is locked, read-only for this user, or an
   * agent is changing it. Only the **Run data** tab is shown.
   */
  readOnly?: boolean;
}

const InspectionPanel = memo(function InspectionPanel({
  selectedNode,
  readOnly = false,
}: InspectionPanelProps) {
  const { t } = useTranslation();
  const panelTab = useRunInspectionStore((state) => state.panelTab);
  const setPanelTab = useRunInspectionStore((state) => state.setPanelTab);
  const activeTab: InspectionPanelTab = readOnly ? "runData" : panelTab;

  return (
    <AnimatePresence mode="wait">
      {selectedNode && selectedNode.type === "genericNode" && (
        <Panel
          position="top-right"
          className={cn(
            "!top-[3rem] !-right-2 !bottom-10 relative",
            "w-[340px]",
            "pointer-events-none",
          )}
        >
          <motion.div
            initial={{ x: "100%", opacity: 0 }}
            animate={{ x: 0, opacity: 1 }}
            exit={{ x: "100%", opacity: 0 }}
            transition={{ duration: 0, ease: "easeInOut" }}
            className={cn(
              "max-h-full w-[320px] ml-auto",
              "rounded-xl border bg-background shadow-lg",
              "overflow-y-auto overflow-x-visible flex flex-col pointer-events-auto",
            )}
          >
            <InspectionPanelHeader tab={activeTab} />
            <Separator className="my-0.5" />
            {readOnly ? (
              <RunDataTab data={selectedNode.data} key={selectedNode.id} />
            ) : (
              <Tabs
                value={activeTab}
                onValueChange={(value) =>
                  setPanelTab(value as InspectionPanelTab)
                }
              >
                <TabsList className="h-9 justify-start gap-1 border-b px-2">
                  <TabsTrigger
                    value="parameters"
                    className="text-xs"
                    data-testid="inspection-panel-tab-parameters"
                  >
                    {t("inspectionPanel.tabs.parameters")}
                  </TabsTrigger>
                  <TabsTrigger
                    value="runData"
                    className="text-xs"
                    data-testid="inspection-panel-tab-run-data"
                  >
                    {t("inspectionPanel.tabs.runData")}
                  </TabsTrigger>
                </TabsList>
                <TabsContent value="parameters" className="mt-0">
                  <InspectionPanelFields
                    data={selectedNode.data}
                    key={selectedNode.id}
                  />
                </TabsContent>
                <TabsContent value="runData" className="mt-0">
                  <RunDataTab data={selectedNode.data} key={selectedNode.id} />
                </TabsContent>
              </Tabs>
            )}
          </motion.div>
        </Panel>
      )}
    </AnimatePresence>
  );
});

export default InspectionPanel;
