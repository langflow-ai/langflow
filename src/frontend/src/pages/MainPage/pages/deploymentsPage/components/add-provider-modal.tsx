import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogTitle,
} from "@/components/ui/dialog";
import { usePatchProviderAccount } from "@/controllers/API/queries/deployment-provider-accounts/use-patch-provider-account";
import { usePostProviderAccount } from "@/controllers/API/queries/deployment-provider-accounts/use-post-provider-account";
import { useErrorAlert } from "../hooks/use-error-alert";
import {
  DEPLOYMENT_PROVIDERS,
  type DeploymentProvider,
  FLY_PROVIDER_KEY,
  getProviderKeyForType,
  type ProviderAccount,
  type ProviderCredentials,
} from "../types";
import ProviderCredentialsForm from "./provider-credentials-form";
import ProviderModalIntro from "./provider-modal-intro";

interface AddProviderModalProps {
  open: boolean;
  setOpen: (open: boolean) => void;
  provider?: ProviderAccount | null;
}

const EMPTY_CREDENTIALS: ProviderCredentials = {
  name: "",
  provider_key: "watsonx-orchestrate",
  url: "",
  api_key: "",
};

export default function AddProviderModal({
  open,
  setOpen,
  provider = null,
}: AddProviderModalProps) {
  const { t } = useTranslation();
  const isEditMode = !!provider;
  const [credentials, setCredentials] =
    useState<ProviderCredentials>(EMPTY_CREDENTIALS);
  const [isSaving, setIsSaving] = useState(false);
  const [newProvider, setNewProvider] = useState<DeploymentProvider>(
    DEPLOYMENT_PROVIDERS[0],
  );
  const isFly = provider
    ? provider.provider_key === FLY_PROVIDER_KEY
    : newProvider.type === "fly";

  const { mutateAsync: createProviderAccount } = usePostProviderAccount();
  const { mutateAsync: updateProviderAccount } = usePatchProviderAccount();
  const showError = useErrorAlert();

  const trimmedName = credentials.name.trim();
  const trimmedApiKey = credentials.api_key.trim();
  const trimmedUrl = credentials.url.trim();
  const providerUrl =
    typeof provider?.provider_data?.url === "string"
      ? provider.provider_data.url
      : "";
  const providerOrgSlug =
    typeof provider?.provider_data?.org_slug === "string"
      ? provider.provider_data.org_slug
      : "";
  const initialName = provider?.name ?? "";
  const canSave = isEditMode
    ? trimmedName !== "" &&
      (trimmedName !== initialName || trimmedApiKey !== "")
    : trimmedName !== "" &&
      trimmedApiKey !== "" &&
      (isFly || trimmedUrl !== "");

  useEffect(() => {
    if (!open) return;
    setCredentials(
      provider
        ? {
            name: provider.name,
            provider_key: provider.provider_key,
            url: providerUrl,
            api_key: "",
            org_slug: providerOrgSlug,
          }
        : EMPTY_CREDENTIALS,
    );
    if (!provider) setNewProvider(DEPLOYMENT_PROVIDERS[0]);
  }, [open, provider, providerUrl, providerOrgSlug]);

  function handleClose() {
    if (isSaving) return;
    setCredentials(EMPTY_CREDENTIALS);
    setOpen(false);
  }

  async function handleSave() {
    if (!canSave) return;
    try {
      setIsSaving(true);
      if (provider) {
        await updateProviderAccount({
          provider_id: provider.id,
          name: trimmedName,
          ...(trimmedApiKey
            ? {
                provider_data: {
                  api_key: trimmedApiKey,
                },
              }
            : {}),
        });
      } else {
        const trimmedOrgSlug = credentials.org_slug?.trim() ?? "";
        await createProviderAccount({
          name: trimmedName,
          provider_key: getProviderKeyForType(newProvider.type),
          provider_data: isFly
            ? {
                api_key: trimmedApiKey,
                ...(trimmedOrgSlug ? { org_slug: trimmedOrgSlug } : {}),
              }
            : {
                url: trimmedUrl,
                api_key: trimmedApiKey,
              },
        });
      }
      setCredentials(EMPTY_CREDENTIALS);
      setOpen(false);
    } catch (err: unknown) {
      showError(
        provider
          ? t("deployments.failedToUpdateEnvironment")
          : t("deployments.failedToCreateEnvironment"),
        err,
      );
    } finally {
      setIsSaving(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={(value) => !value && handleClose()}>
      <DialogContent className="sm:max-w-[500px]">
        <DialogTitle data-testid="add-provider-modal-title">
          {provider
            ? t("deployments.configureEnvironment")
            : t("deployments.addEnvironment")}
        </DialogTitle>
        <DialogDescription className="sr-only">
          {provider
            ? `Configure environment ${provider.name}.`
            : "Add a new deployment environment."}
        </DialogDescription>

        <div className="flex flex-col gap-4 pt-2">
          <ProviderModalIntro
            provider={provider}
            selectedProvider={newProvider}
            onSelectProvider={(next) => {
              if (next.id === newProvider.id) return;
              // Credentials belong to one provider. Never carry a key over to another.
              setCredentials((prev) => ({
                ...EMPTY_CREDENTIALS,
                name: prev.name,
              }));
              setNewProvider(next);
            }}
          />

          <ProviderCredentialsForm
            credentials={credentials}
            onCredentialsChange={setCredentials}
            apiKeyRequired={!provider}
            urlRequired={!provider}
            urlReadOnly={!!provider}
            variant={isFly ? "fly" : "watsonx"}
          />
        </div>

        <div className="flex items-center justify-end gap-3 pt-4">
          <Button
            variant="outline"
            onClick={handleClose}
            disabled={isSaving}
            data-testid="add-provider-cancel"
          >
            {t("deployments.cancelButton")}
          </Button>
          <Button
            onClick={handleSave}
            disabled={!canSave || isSaving}
            data-testid="add-provider-save"
          >
            {isSaving
              ? t("deployments.saving")
              : provider
                ? t("deployments.updateButton")
                : t("deployments.saveButton")}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
