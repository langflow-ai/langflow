import { useId, useState } from "react";
import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import { Input } from "@/components/ui/input";
import type { ProviderCredentials } from "../types";

interface ProviderCredentialsFormProps {
  credentials: ProviderCredentials;
  onCredentialsChange: (credentials: ProviderCredentials) => void;
  layout?: "single-column" | "two-column";
  apiKeyRequired?: boolean;
  urlRequired?: boolean;
  urlReadOnly?: boolean;
  /** Fly.io asks for a token and an organization instead of an instance URL. */
  variant?: "watsonx" | "fly";
}

export default function ProviderCredentialsForm({
  credentials,
  onCredentialsChange,
  layout = "single-column",
  apiKeyRequired = true,
  urlRequired = true,
  urlReadOnly = false,
  variant = "watsonx",
}: ProviderCredentialsFormProps) {
  const { t } = useTranslation();
  const [showApiKey, setShowApiKey] = useState(false);
  const nameId = useId();
  const urlId = useId();
  const apiKeyId = useId();
  const isFly = variant === "fly";

  const flyOrganizationField = (
    <div className="flex flex-col">
      <label htmlFor={urlId} className="pb-2 text-sm font-medium">
        {t("deployments.flyFieldOrganization")}{" "}
        <span className="text-muted-foreground">
          ({t("deployments.optional")})
        </span>
      </label>
      <Input
        id={urlId}
        type="text"
        placeholder="personal"
        className="bg-muted"
        value={credentials.org_slug ?? ""}
        disabled={urlReadOnly}
        readOnly={urlReadOnly}
        data-testid="fly-org-slug-input"
        onChange={(e) =>
          onCredentialsChange({
            ...credentials,
            org_slug: e.target.value,
          })
        }
      />
      {!urlReadOnly && (
        <span className="pt-2 text-xs text-muted-foreground">
          {t("deployments.flyOrganizationHint")}
        </span>
      )}
    </div>
  );

  const urlAndApiKeyFields = (
    <>
      {isFly ? (
        flyOrganizationField
      ) : (
        <div className="flex flex-col">
          <label htmlFor={urlId} className="pb-2 text-sm font-medium">
            {t("deployments.fieldServiceInstanceUrl")}{" "}
            {urlRequired ? (
              <>
                <span className="text-destructive" aria-hidden="true">
                  *
                </span>
                <span className="sr-only">{t("deployments.required")}</span>
              </>
            ) : null}
          </label>
          <Input
            id={urlId}
            type="url"
            placeholder={t("deployments.placeholderApiUrl")}
            className="bg-muted"
            value={credentials.url}
            disabled={urlReadOnly}
            readOnly={urlReadOnly}
            aria-required={urlRequired}
            onChange={(e) =>
              onCredentialsChange({
                ...credentials,
                url: e.target.value,
              })
            }
          />
        </div>
      )}
      <div className="flex flex-col">
        <label htmlFor={apiKeyId} className="pb-2 text-sm font-medium">
          {isFly
            ? t("deployments.flyFieldApiToken")
            : t("deployments.fieldApiKey")}{" "}
          {apiKeyRequired ? (
            <>
              <span className="text-destructive" aria-hidden="true">
                *
              </span>
              <span className="sr-only">{t("deployments.required")}</span>
            </>
          ) : (
            <span className="text-muted-foreground">
              ({t("deployments.optional")})
            </span>
          )}
        </label>
        <div className="relative">
          <Input
            id={apiKeyId}
            type={showApiKey ? "text" : "password"}
            className="bg-muted pr-10"
            data-testid="provider-api-key-input"
            value={credentials.api_key}
            aria-required={apiKeyRequired}
            onChange={(e) =>
              onCredentialsChange({
                ...credentials,
                api_key: e.target.value,
              })
            }
          />
          <button
            type="button"
            aria-label={
              showApiKey
                ? t("deployments.hideApiKey")
                : t("deployments.showApiKey")
            }
            className="absolute right-2 top-1/2 -translate-y-1/2 text-muted-foreground hover:text-foreground"
            onClick={() => setShowApiKey((prev) => !prev)}
          >
            <ForwardedIconComponent
              name={showApiKey ? "EyeOff" : "Eye"}
              className="h-4 w-4"
            />
          </button>
        </div>
        {!apiKeyRequired && (
          <span className="pt-2 text-xs text-muted-foreground">
            {isFly
              ? t("deployments.flyLeaveBlankToken")
              : t("deployments.leaveBlankCredential")}
          </span>
        )}
        {isFly && apiKeyRequired && (
          <span className="pt-2 text-xs text-muted-foreground">
            {t("deployments.flyApiTokenHint")}
          </span>
        )}
      </div>
    </>
  );

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-col">
        <label htmlFor={nameId} className="pb-2 text-sm font-medium">
          {t("deployments.fieldName")}{" "}
          <span className="text-destructive" aria-hidden="true">
            *
          </span>
          <span className="sr-only">{t("deployments.required")}</span>
        </label>
        <Input
          id={nameId}
          type="text"
          placeholder={t("deployments.placeholderEnvironmentName")}
          className="bg-muted"
          data-testid="provider-name-input"
          value={credentials.name}
          aria-required="true"
          onChange={(e) =>
            onCredentialsChange({
              ...credentials,
              name: e.target.value,
            })
          }
        />
      </div>
      {layout === "two-column" ? (
        <div className="grid grid-cols-2 gap-4">{urlAndApiKeyFields}</div>
      ) : (
        urlAndApiKeyFields
      )}
    </div>
  );
}
