import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { useGetProviderAccounts } from "@/controllers/API/queries/deployment-provider-accounts/use-get-provider-accounts";
import { cn } from "@/utils/utils";
import { useDeploymentStepper } from "../contexts/deployment-stepper-context";
import {
  DEPLOYMENT_PROVIDERS,
  type DeploymentProvider,
  getProviderKeyForType,
  type ProviderAccount,
} from "../types";
import { handleTabListKeyDown } from "../utils/tab-keyboard-navigation";
import ProviderCredentialsForm from "./provider-credentials-form";
import ProviderHelpText from "./provider-help-text";
import ProviderPicker from "./provider-picker";
import { RadioSelectItem } from "./radio-select-item";

const PROVIDERS: DeploymentProvider[] = DEPLOYMENT_PROVIDERS;

type EnvironmentTab = "existing" | "new";

const ENVIRONMENT_TABS: EnvironmentTab[] = ["existing", "new"];

function EnvironmentTabToggle({
  activeTab,
  onTabChange,
}: {
  activeTab: EnvironmentTab;
  onTabChange: (tab: EnvironmentTab) => void;
}) {
  const { t } = useTranslation();

  return (
    <div className="rounded-xl border border-border bg-muted p-1">
      <div
        role="tablist"
        aria-label={t("deployments.environmentTabsAriaLabel")}
        className="grid grid-cols-2 gap-4"
      >
        {ENVIRONMENT_TABS.map((tab, index) => (
          <button
            key={tab}
            id={`environment-tab-${tab}`}
            type="button"
            role="tab"
            aria-selected={activeTab === tab}
            aria-controls={`environment-panel-${tab}`}
            tabIndex={activeTab === tab ? 0 : -1}
            onClick={() => onTabChange(tab)}
            onKeyDown={(event) =>
              handleTabListKeyDown(
                event,
                index,
                ENVIRONMENT_TABS,
                onTabChange,
                "environment-tab",
              )
            }
            className={cn(
              "rounded-lg py-2 text-sm transition-colors",
              activeTab === tab
                ? "bg-background"
                : "text-muted-foreground hover:text-foreground",
            )}
          >
            {tab === "existing"
              ? t("deployments.chooseExistingEnvironment")
              : t("deployments.addNewEnvironment")}
          </button>
        ))}
      </div>
    </div>
  );
}

function EnvironmentList({
  environments,
  selectedEnvironment,
  onSelectEnvironment,
}: {
  environments: ProviderAccount[];
  selectedEnvironment: ProviderAccount | null;
  onSelectEnvironment: (environment: ProviderAccount) => void;
}) {
  const { t } = useTranslation();
  return (
    <div className="flex flex-col gap-3">
      <span className="text-sm text-muted-foreground">
        {t("deployments.selectFromExistingEnvironments")}
      </span>
      <div
        role="radiogroup"
        aria-label={t("deployments.ariaExistingEnvironments")}
        className="flex flex-col gap-3"
      >
        {environments.map((environment) => {
          const isSelected = selectedEnvironment?.id === environment.id;
          return (
            <RadioSelectItem
              key={environment.id}
              name="environment"
              value={environment.id}
              selected={isSelected}
              onChange={() => onSelectEnvironment(environment)}
              data-testid={`provider-item-${environment.id}`}
            >
              <span className="flex flex-col">
                <span className="text-sm font-medium leading-tight">
                  {environment.name}
                </span>
                <span className="text-sm leading-tight text-muted-foreground">
                  {typeof environment.provider_data?.org_slug === "string"
                    ? environment.provider_data.org_slug
                    : typeof environment.provider_data?.url === "string"
                      ? environment.provider_data.url
                      : "—"}
                </span>
              </span>
            </RadioSelectItem>
          );
        })}
      </div>
    </div>
  );
}

export default function StepProvider() {
  const { t } = useTranslation();
  const {
    selectedProvider,
    setSelectedProvider,
    selectedInstance,
    setSelectedInstance,
    credentials,
    setCredentials,
  } = useDeploymentStepper();
  const { data: providerAccountsData } = useGetProviderAccounts({});
  useEffect(() => {
    if (!selectedProvider) setSelectedProvider(PROVIDERS[0]);
  }, [selectedProvider, setSelectedProvider]);

  const provider = selectedProvider ?? PROVIDERS[0];
  const isFly = provider.type === "fly";
  const providerKey = getProviderKeyForType(provider.type);
  // Each provider only offers the accounts that were connected to it.
  const environments = (providerAccountsData?.provider_accounts ?? []).filter(
    (environment) => environment.provider_key === providerKey,
  );
  const hasEnvironments = environments.length > 0;

  const [environmentTab, setEnvironmentTab] = useState<EnvironmentTab>("new");

  useEffect(() => {
    setEnvironmentTab(environments.length > 0 ? "existing" : "new");
  }, [environments.length, providerKey]);

  return (
    <div className="flex h-full w-full flex-col gap-6 overflow-y-auto py-3">
      <h2 className="text-lg font-semibold">{t("deployments.provider")}</h2>

      <div className="flex flex-col gap-3">
        <ProviderPicker
          selectedProviderId={provider.id}
          onSelect={setSelectedProvider}
        />
        <ProviderHelpText providerType={provider.type} />
      </div>

      {hasEnvironments ? (
        <div className="flex flex-col gap-4">
          <EnvironmentTabToggle
            activeTab={environmentTab}
            onTabChange={setEnvironmentTab}
          />
          <div
            id="environment-panel-existing"
            role="tabpanel"
            aria-labelledby="environment-tab-existing"
            hidden={environmentTab !== "existing"}
          >
            <EnvironmentList
              environments={environments}
              selectedEnvironment={selectedInstance}
              onSelectEnvironment={setSelectedInstance}
            />
          </div>
          <div
            id="environment-panel-new"
            role="tabpanel"
            aria-labelledby="environment-tab-new"
            hidden={environmentTab !== "new"}
          >
            <ProviderCredentialsForm
              credentials={credentials}
              onCredentialsChange={setCredentials}
              layout="two-column"
              variant={isFly ? "fly" : "watsonx"}
            />
          </div>
        </div>
      ) : (
        <ProviderCredentialsForm
          credentials={credentials}
          onCredentialsChange={setCredentials}
          layout="two-column"
          variant={isFly ? "fly" : "watsonx"}
        />
      )}
    </div>
  );
}
