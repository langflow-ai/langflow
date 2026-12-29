import { useState } from "react";
import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import { Button } from "@/components/ui/button";
import type { FlyDeploymentCreateResult } from "../types";

interface FlyDeploymentSuccessContentProps {
  deploymentName?: string;
  result: FlyDeploymentCreateResult;
  showTestButton: boolean;
  onTest: () => void;
}

const MASKED_KEY = "••••••••••••••••••••••••";

function buildCurl(runUrl: string, apiKey: string) {
  return [
    `curl -X POST "${runUrl}" \\`,
    `  -H "x-api-key: ${apiKey}" \\`,
    `  -H "Content-Type: application/json" \\`,
    `  -d '{"input_value": "Hello", "input_type": "chat", "output_type": "chat"}'`,
  ].join("\n");
}

function CopyButton({
  value,
  label,
  testId,
}: {
  value: string;
  label: string;
  testId: string;
}) {
  const { t } = useTranslation();
  const [copied, setCopied] = useState(false);
  const [failed, setFailed] = useState(false);
  return (
    <Button
      variant="outline"
      size="sm"
      className="h-8 shrink-0 gap-1.5"
      data-testid={testId}
      aria-label={label}
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(value);
        } catch {
          // The browser refused clipboard access. The text is on screen to copy by hand.
          setFailed(true);
          setTimeout(() => setFailed(false), 4000);
          return;
        }
        setFailed(false);
        setCopied(true);
        setTimeout(() => setCopied(false), 2000);
      }}
    >
      <ForwardedIconComponent
        name={copied ? "Check" : "Copy"}
        className="h-3.5 w-3.5"
      />
      {failed
        ? t("deployments.flyCopyFailed")
        : copied
          ? t("deployments.flyCopied")
          : t("deployments.flyCopy")}
    </Button>
  );
}

export default function FlyDeploymentSuccessContent({
  deploymentName,
  result,
  showTestButton,
  onTest,
}: FlyDeploymentSuccessContentProps) {
  const { t } = useTranslation();
  const [showKey, setShowKey] = useState(false);
  const firstFlow = result.flows[0];
  const runUrl = firstFlow?.run_url ?? `${result.url}/api/v1/run/<flow>`;
  const shownKey = showKey ? result.api_key : MASKED_KEY;

  return (
    <div
      className="flex flex-1 flex-col gap-4 py-3"
      data-testid="fly-deployment-success"
    >
      <div className="flex items-center gap-3">
        <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full border-2 border-accent-emerald">
          <ForwardedIconComponent
            name="Check"
            className="h-5 w-5 text-accent-emerald-foreground"
          />
        </div>
        <div className="flex min-w-0 flex-col">
          <h3 className="text-lg font-semibold text-foreground">
            {t("deployments.flyDeployedTitle", {
              name: deploymentName || result.app_name,
            })}
          </h3>
          <a
            href={result.url}
            target="_blank"
            rel="noopener noreferrer"
            className="truncate text-sm text-muted-foreground hover:underline"
            data-testid="fly-deployment-url"
          >
            {result.url}
          </a>
        </div>
      </div>

      <div className="flex flex-col gap-2">
        <span className="text-sm font-medium">
          {t("deployments.flyApiKeyLabel")}
        </span>
        <div className="flex items-center gap-2">
          <code
            className="min-w-0 flex-1 truncate rounded-md border border-border bg-muted px-3 py-2 font-mono text-xs"
            data-testid="fly-deployment-api-key"
          >
            {shownKey}
          </code>
          <Button
            variant="outline"
            size="sm"
            className="h-8 shrink-0"
            aria-label={
              showKey
                ? t("deployments.hideApiKey")
                : t("deployments.showApiKey")
            }
            onClick={() => setShowKey((prev) => !prev)}
          >
            <ForwardedIconComponent
              name={showKey ? "EyeOff" : "Eye"}
              className="h-3.5 w-3.5"
            />
          </Button>
          <CopyButton
            value={result.api_key}
            label={t("deployments.flyCopyApiKey")}
            testId="fly-deployment-copy-key"
          />
        </div>
        <p className="flex items-start gap-1.5 text-xs text-muted-foreground">
          <ForwardedIconComponent
            name="TriangleAlert"
            className="mt-0.5 h-3.5 w-3.5 shrink-0 text-accent-amber-foreground"
          />
          {t("deployments.flyApiKeyOnce")}
        </p>
      </div>

      <div className="flex flex-col gap-2">
        <div className="flex items-center justify-between gap-2">
          <span className="text-sm font-medium">
            {t("deployments.flyCallItLabel")}
          </span>
          <CopyButton
            value={buildCurl(runUrl, result.api_key)}
            label={t("deployments.flyCopyCommand")}
            testId="fly-deployment-copy-curl"
          />
        </div>
        <pre
          className="overflow-x-auto rounded-md border border-border bg-muted p-3 font-mono text-xs leading-relaxed"
          data-testid="fly-deployment-curl"
        >
          {buildCurl(runUrl, shownKey)}
        </pre>
        {result.flows.length > 1 && (
          <ul className="flex flex-col gap-1 text-xs text-muted-foreground">
            {result.flows.map((flow) => (
              <li key={flow.endpoint_name} className="truncate">
                <span className="font-medium text-foreground">{flow.name}</span>
                {" — "}
                <span className="font-mono">{flow.run_url}</span>
              </li>
            ))}
          </ul>
        )}
      </div>

      <div className="mt-auto flex items-center justify-between gap-3">
        <a
          href={`https://fly.io/apps/${result.app_name}`}
          target="_blank"
          rel="noopener noreferrer"
          className="inline-flex items-center gap-1 text-sm font-semibold text-foreground hover:underline"
        >
          {t("deployments.flyManageApp")}
          <ForwardedIconComponent name="ArrowUpRight" className="h-4 w-4" />
        </a>
        {showTestButton && (
          <Button
            variant="outline"
            className="gap-2"
            data-testid="deployment-stepper-test"
            onClick={onTest}
          >
            <ForwardedIconComponent name="Play" className="h-4 w-4" />
            {t("deployments.testDeployment")}
          </Button>
        )}
      </div>
    </div>
  );
}
