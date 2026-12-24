import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import { Badge } from "@/components/ui/badge";
import {
  type DeploymentProvider,
  FLY_PROVIDER_KEY,
  getDeploymentProviderByKey,
  type ProviderAccount,
} from "../types";
import ProviderHelpText from "./provider-help-text";
import ProviderPicker from "./provider-picker";

interface ProviderModalIntroProps {
  /** The account being edited. Leave empty when adding a new one. */
  provider?: ProviderAccount | null;
  /** When adding: the provider the new account is for. */
  selectedProvider?: DeploymentProvider;
  onSelectProvider?: (provider: DeploymentProvider) => void;
}

export default function ProviderModalIntro({
  provider,
  selectedProvider,
  onSelectProvider,
}: ProviderModalIntroProps) {
  const { t } = useTranslation();

  if (!provider && selectedProvider && onSelectProvider) {
    return (
      <div className="flex flex-col gap-3">
        <ProviderPicker
          name="add-environment-provider"
          selectedProviderId={selectedProvider.id}
          onSelect={onSelectProvider}
        />
        <ProviderHelpText providerType={selectedProvider.type} />
      </div>
    );
  }

  const knownProvider = getDeploymentProviderByKey(provider?.provider_key);
  return (
    <div className="flex flex-col gap-3">
      <div className="flex items-center gap-3 rounded-lg border border-border bg-muted p-3">
        <ForwardedIconComponent
          name={knownProvider?.icon ?? "WatsonxOrchestrate"}
          className="h-8 w-8 text-foreground"
        />
        <span className="text-sm font-medium">
          {knownProvider?.name ?? "watsonx Orchestrate"}
        </span>
        <Badge variant="purpleStatic" size="xq" className="shrink-0">
          Beta
        </Badge>
      </div>
      {provider ? (
        <p className="text-sm text-muted-foreground">
          {provider.provider_key === FLY_PROVIDER_KEY
            ? t("deployments.flyUpdateEnvironmentDescription")
            : t("deployments.updateEnvironmentDescription")}
        </p>
      ) : (
        <ProviderHelpText providerType="watsonx" />
      )}
    </div>
  );
}
