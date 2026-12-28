import { useTranslation } from "react-i18next";
import { decorateWxoUrl } from "@/utils/decorate-wxo-url";
import type { DeploymentProviderType } from "../types";

export const FLY_SIGN_UP_URL = "https://fly.io/app/sign-up";
export const FLY_CREATE_TOKEN_URL = "https://fly.io/tokens/create";
export const FLY_PRICING_URL = "https://fly.io/docs/about/pricing/";

const LINK_CLASS = "font-medium text-primary hover:underline";

interface ProviderHelpTextProps {
  providerType: DeploymentProviderType;
}

/** What connecting a provider does, where to sign up, and where to get credentials. */
export default function ProviderHelpText({
  providerType,
}: ProviderHelpTextProps) {
  const { t } = useTranslation();

  if (providerType === "fly") {
    return (
      <div
        className="flex flex-col gap-1 text-sm text-muted-foreground"
        data-testid="fly-provider-help"
      >
        <p>
          {t("deployments.flyConfigureCredentials")}{" "}
          <a
            href={FLY_PRICING_URL}
            target="_blank"
            rel="noopener noreferrer"
            className={LINK_CLASS}
          >
            {t("deployments.flySeePricing")}
          </a>
          .
        </p>
        <p>
          {t("deployments.flyNewToFly")}{" "}
          <a
            href={FLY_SIGN_UP_URL}
            target="_blank"
            rel="noopener noreferrer"
            className={LINK_CLASS}
            data-testid="fly-sign-up-link"
          >
            {t("deployments.flySignUp")}
          </a>
          . {t("deployments.wxoAlreadyHaveAccount")}{" "}
          <a
            href={FLY_CREATE_TOKEN_URL}
            target="_blank"
            rel="noopener noreferrer"
            className={LINK_CLASS}
            data-testid="fly-create-token-link"
          >
            {t("deployments.flyCreateToken")}
          </a>
          .
        </p>
      </div>
    );
  }

  return (
    <p className="text-sm text-muted-foreground">
      {t("deployments.wxoConfigureCredentials")}{" "}
      <a
        href={decorateWxoUrl(
          "https://www.ibm.com/products/watsonx-orchestrate#pricing",
          "signup-pricing",
        )}
        target="_blank"
        rel="noopener noreferrer"
        className={LINK_CLASS}
      >
        {t("deployments.wxoSignUp")}
      </a>
      . {t("deployments.wxoAlreadyHaveAccount")}{" "}
      <a
        href={decorateWxoUrl(
          "https://www.ibm.com/docs/en/watsonx/watson-orchestrate/base?topic=api-getting-started",
          "docs-credentials",
        )}
        target="_blank"
        rel="noopener noreferrer"
        className={LINK_CLASS}
      >
        {t("deployments.wxoFindCredentials")}
      </a>
      .
    </p>
  );
}
