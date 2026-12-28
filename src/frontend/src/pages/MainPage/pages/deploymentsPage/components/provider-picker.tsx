import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import { Badge } from "@/components/ui/badge";
import { cn } from "@/utils/utils";
import { DEPLOYMENT_PROVIDERS, type DeploymentProvider } from "../types";

interface ProviderPickerProps {
  selectedProviderId: string;
  onSelect: (provider: DeploymentProvider) => void;
  /** Distinguishes the radio group when two pickers are mounted. */
  name?: string;
}

/** Radio cards for choosing where a deployment runs. */
export default function ProviderPicker({
  selectedProviderId,
  onSelect,
  name = "deployment-provider",
}: ProviderPickerProps) {
  const { t } = useTranslation();
  return (
    <div
      role="radiogroup"
      aria-label={t("deployments.provider")}
      className="grid grid-cols-2 gap-3"
    >
      {DEPLOYMENT_PROVIDERS.map((option) => {
        const isSelected = option.id === selectedProviderId;
        return (
          <label
            key={option.id}
            data-testid={`deployment-provider-${option.id}`}
            className={cn(
              "flex cursor-pointer items-center gap-3 rounded-lg border bg-muted p-3 transition-colors",
              "has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-ring has-[:focus-visible]:ring-offset-2 has-[:focus-visible]:ring-offset-background",
              isSelected
                ? "border-2 border-foreground"
                : "border-border hover:border-muted-foreground",
            )}
          >
            <input
              type="radio"
              name={name}
              value={option.id}
              checked={isSelected}
              onChange={() => onSelect(option)}
              className="sr-only"
            />
            <ForwardedIconComponent
              name={option.icon}
              className="h-8 w-8 shrink-0 text-foreground"
            />
            <span className="text-sm font-medium">{option.name}</span>
            <Badge variant="purpleStatic" size="xq" className="shrink-0">
              Beta
            </Badge>
          </label>
        );
      })}
    </div>
  );
}
