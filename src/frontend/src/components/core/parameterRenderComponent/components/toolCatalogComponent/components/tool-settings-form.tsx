import { useTranslation } from "react-i18next";
import type { handleOnNewValueType } from "@/CustomNodes/hooks/use-handle-new-value";
import { ParameterRenderComponent } from "@/components/core/parameterRenderComponent";
import type { APIClassType } from "@/types/api";
import type { SettingsField } from "../tool-catalog.types";

// shortcut: fields that refresh their own options (refresh_button,
// real_time_refresh) keep the palette's options here, because the rebuilt
// template has no node to land on; route it into the row if users need them.
const ignoreNodeClass = () => undefined;

export function ToolSettingsForm({
  fieldIdPrefix,
  nodeClass,
  basicFields,
  advancedFields,
  disabled,
  onChange,
}: {
  fieldIdPrefix: string;
  nodeClass: APIClassType;
  basicFields: SettingsField[];
  advancedFields: SettingsField[];
  disabled: boolean;
  onChange: (name: string) => handleOnNewValueType;
}) {
  const { t } = useTranslation();

  if (basicFields.length === 0 && advancedFields.length === 0) {
    return (
      <p className="text-sm text-muted-foreground">
        {t("toolCatalog.noSettings")}
      </p>
    );
  }

  const renderField = ({ name, field }: SettingsField) => {
    const labelId = `${fieldIdPrefix}-${name}-label`;
    return (
      <div key={name} className="flex min-w-0 flex-col gap-1">
        <span id={labelId} className="text-sm font-medium">
          {field.display_name || name}
          {field.required && (
            <span className="text-destructive" aria-hidden="true">
              {" *"}
            </span>
          )}
        </span>
        {field.info && (
          <p className="whitespace-pre-line text-xs text-muted-foreground [overflow-wrap:anywhere]">
            {field.info.trim()}
          </p>
        )}
        <ParameterRenderComponent
          handleOnNewValue={onChange(name)}
          name={name}
          nodeId={fieldIdPrefix}
          templateData={field}
          templateValue={field.value}
          editNode={false}
          showParameter
          inspectionPanel={false}
          handleNodeClass={ignoreNodeClass}
          nodeClass={nodeClass}
          disabled={disabled}
          ariaLabelledBy={labelId}
        />
      </div>
    );
  };

  return (
    <div className="flex flex-col gap-4">
      {basicFields.map(renderField)}
      {advancedFields.length > 0 && (
        <details className="flex flex-col gap-4">
          <summary className="cursor-pointer text-sm font-medium">
            {t("toolCatalog.advancedSettings", {
              count: advancedFields.length,
            })}
          </summary>
          <div className="mt-3 flex flex-col gap-4">
            {advancedFields.map(renderField)}
          </div>
        </details>
      )}
    </div>
  );
}
