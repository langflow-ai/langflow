import { useTranslation } from "react-i18next";
import { useParams } from "react-router-dom";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import { Button } from "@/components/ui/button";
import { useGetAgents } from "@/controllers/API/queries/agents";
import CustomLoader from "@/customization/components/custom-loader";
import { useCustomNavigate } from "@/customization/hooks/use-custom-navigate";
import { useDocumentTitle } from "@/hooks/use-document-title";
import AgentChat from "./components/agent-chat";

/** /agents/:agentId — one conversation with one agent. */
export default function AgentsPage() {
  const { t } = useTranslation();
  const navigate = useCustomNavigate();
  const { agentId } = useParams();
  const { data: agents = [], isLoading } = useGetAgents();
  const agent = agents.find((item) => item.id === agentId);

  useDocumentTitle(agent?.display_name ?? t("agents.title"));

  if (isLoading) {
    return (
      <div className="flex flex-1 items-center justify-center">
        <CustomLoader remSize={12} />
      </div>
    );
  }

  if (!agent) {
    return (
      <div className="flex flex-1 flex-col items-center justify-center gap-3 text-center">
        <ForwardedIconComponent
          name="Ghost"
          className="h-8 w-8 text-muted-foreground"
        />
        <p className="text-sm text-muted-foreground">{t("agents.notFound")}</p>
        <Button variant="outline" onClick={() => navigate("/agents")}>
          {t("agents.backToAgents")}
        </Button>
      </div>
    );
  }

  return <AgentChat key={agent.id} agent={agent} />;
}
