import { useState } from "react";
import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { useGetVoiceModels } from "@/controllers/API/queries/voice-control/use-get-voice-models";
import { useSetActionModel } from "@/controllers/API/queries/voice-control/use-set-action-model";
import type { ActionModelChoice } from "@/controllers/API/queries/voice-control/voice-control-api";
import { useCustomNavigate } from "@/customization/hooks/use-custom-navigate";
import useAlertStore from "@/stores/alertStore";
import { uiLocale } from "@/utils/format-date";
import { cn } from "@/utils/utils";

const idOf = ({ provider, name }: ActionModelChoice) => `${provider}::${name}`;

/** The date has no time zone, so it is read and shown in UTC. */
const day = (date: string) =>
  new Date(`${date}T00:00:00Z`).toLocaleDateString(uiLocale(), {
    dateStyle: "medium",
    timeZone: "UTC",
  });

const showSelected = (item: HTMLElement | null) =>
  item?.scrollIntoView?.({ block: "nearest" });

type Props = {
  /** The person is at the assistant, so the model in use is worth asking for. */
  active: boolean;
  className: string;
};

/** Shows and changes the model that decides the actions. The conversation stays with the voice model. */
export function VoiceModelMenu({ active, className }: Props) {
  const { t } = useTranslation();
  const [reached, setReached] = useState(false);
  const navigate = useCustomNavigate();
  const setErrorData = useAlertStore((state) => state.setErrorData);
  const { data, isError } = useGetVoiceModels({ enabled: active || reached });
  const { mutate, isPending, variables } = useSetActionModel({
    retry: 0,
    onError: () => setErrorData({ title: t("voiceControl.actionModelError") }),
  });

  const options = data?.action_options ?? [];
  const providers = [...new Set(options.map(({ provider }) => provider))];
  const chosen = isPending ? variables : data?.action;
  const chosenId = chosen ? idOf(chosen) : "";
  const title = t("voiceControl.actionModel");

  return (
    // Not modal: the pointer can leave the orb, so its tooltip goes away.
    <DropdownMenu modal={false} onOpenChange={setReached}>
      <DropdownMenuTrigger asChild>
        <button
          type="button"
          aria-label={chosen ? `${title}: ${chosen.name}` : title}
          data-testid="voice-action-model"
          onFocus={() => setReached(true)}
          className={cn(className, "gap-1 px-2")}
        >
          {chosen && (
            <span className="max-w-40 truncate [@media(pointer:coarse)]:hidden">
              {chosen.name}
            </span>
          )}
          <ForwardedIconComponent name="ChevronDown" className="h-3 w-3" />
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent
        side="top"
        align="end"
        // Lines the menu up with the orb, past the button that hides it.
        alignOffset={-29}
        className="z-[70] flex max-h-[min(24rem,var(--radix-dropdown-menu-content-available-height))] w-64 flex-col"
      >
        <DropdownMenuLabel>{title}</DropdownMenuLabel>
        {!data && (
          <DropdownMenuItem disabled>
            {isError ? t("errors.failedToLoadModels") : t("assistant.loading")}
          </DropdownMenuItem>
        )}
        <DropdownMenuRadioGroup
          className="min-h-0 overflow-y-auto"
          value={chosenId}
          onValueChange={(id) => {
            const model = options.find((option) => idOf(option) === id);
            if (model) mutate({ provider: model.provider, name: model.name });
          }}
        >
          {providers.map((provider) => {
            const models = options.filter(
              (option) => option.provider === provider,
            );
            return (
              <DropdownMenuGroup key={provider} aria-label={provider}>
                <DropdownMenuLabel className="flex items-center gap-2 text-xs font-medium text-muted-foreground">
                  <ForwardedIconComponent
                    name={models[0].icon}
                    className="h-4 w-4 shrink-0"
                  />
                  {provider}
                </DropdownMenuLabel>
                {models.map((option) => (
                  <DropdownMenuRadioItem
                    key={idOf(option)}
                    ref={idOf(option) === chosenId ? showSelected : undefined}
                    value={idOf(option)}
                    className="gap-2"
                  >
                    <span className="truncate" title={option.name}>
                      {option.name}
                    </span>
                    {option.shutdown_date && (
                      <span className="ml-auto shrink-0 text-xs text-muted-foreground">
                        {t("voiceControl.modelUntil", {
                          date: day(option.shutdown_date),
                        })}
                      </span>
                    )}
                  </DropdownMenuRadioItem>
                ))}
              </DropdownMenuGroup>
            );
          })}
        </DropdownMenuRadioGroup>
        <DropdownMenuSeparator />
        <DropdownMenuItem
          onSelect={() => navigate("/settings/model-providers")}
        >
          {t("modelInput.manageProviders")}
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
