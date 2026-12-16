import { useState } from "react";
import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import { Button } from "@/components/ui/button";
import {
  Command,
  CommandEmpty,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandList,
} from "@/components/ui/command";
import {
  Popover,
  PopoverContent,
  PopoverContentWithoutPortal,
  PopoverTrigger,
} from "@/components/ui/popover";
import { cn } from "@/utils/utils";
import { usePickerSearch } from "../hooks/use-picker-search";
import type { CatalogOption, CatalogOptionGroup } from "../tool-catalog.types";

export function ToolPicker({
  groups,
  isLoading,
  pendingType,
  error,
  disabled,
  usePortal,
  onPick,
  onClose,
}: {
  groups: CatalogOptionGroup[];
  isLoading: boolean;
  pendingType: string | null;
  error: string | null;
  disabled: boolean;
  usePortal: boolean;
  onPick: (option: CatalogOption) => Promise<boolean>;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const { search, setSearch, isSearching, ranked, value, setValue, listRef } =
    usePickerSearch(groups, pendingType === null);
  const Content = usePortal ? PopoverContent : PopoverContentWithoutPortal;

  const handleOpenChange = (next: boolean) => {
    setOpen(next);
    if (!next) {
      setSearch("");
      setValue("");
      onClose();
    }
  };

  const handlePick = async (option: CatalogOption) => {
    if (await onPick(option)) handleOpenChange(false);
  };

  const renderItem = (option: CatalogOption) => (
    <PickerItem
      key={option.componentType}
      option={option}
      isPending={pendingType === option.componentType}
      isDisabled={pendingType !== null}
      onPick={handlePick}
    />
  );

  return (
    <Popover open={open} onOpenChange={handleOpenChange}>
      <PopoverTrigger asChild>
        <Button
          variant="ghost"
          size="iconSm"
          disabled={disabled}
          aria-label={t("toolCatalog.addTool")}
          data-testid="tool-catalog-add"
        >
          <ForwardedIconComponent
            name="Plus"
            className="h-4 w-4"
            aria-hidden="true"
          />
        </Button>
      </PopoverTrigger>
      <Content
        side="bottom"
        align="end"
        avoidCollisions
        className="noflow nowheel nopan nodelete nodrag z-[70] w-[340px] max-w-[90vw] p-0"
      >
        <Command
          label={t("toolCatalog.pickerLabel")}
          shouldFilter={false}
          value={value}
          onValueChange={setValue}
        >
          <CommandInput
            value={search}
            onValueChange={setSearch}
            placeholder={t("toolCatalog.searchPlaceholder")}
            aria-label={t("toolCatalog.searchPlaceholder")}
          />
          {error && (
            <p
              role="alert"
              className="max-h-24 overflow-auto border-b px-3 py-2 text-xs text-destructive [overflow-wrap:anywhere]"
              data-testid="tool-catalog-attach-error"
            >
              {error}
            </p>
          )}
          <CommandList
            ref={listRef}
            label={t("toolCatalog.pickerLabel")}
            className="max-h-[320px]"
          >
            {isLoading ? (
              <p role="status" className="px-3 py-4 text-sm">
                {t("toolCatalog.loadingTools")}
              </p>
            ) : (
              <CommandEmpty className="px-3 py-4 text-sm [overflow-wrap:anywhere]">
                {search.trim()
                  ? t("toolCatalog.noMatches", { query: search.trim() })
                  : t("toolCatalog.noTools")}
              </CommandEmpty>
            )}
            {isSearching
              ? ranked.map(renderItem)
              : groups.map((group) => (
                  <CommandGroup key={group.category} heading={group.label}>
                    {group.options.map(renderItem)}
                  </CommandGroup>
                ))}
          </CommandList>
        </Command>
      </Content>
    </Popover>
  );
}

function PickerItem({
  option,
  isPending,
  isDisabled,
  onPick,
}: {
  option: CatalogOption;
  isPending: boolean;
  isDisabled: boolean;
  onPick: (option: CatalogOption) => void;
}) {
  const { t } = useTranslation();
  const { component } = option;
  return (
    <CommandItem
      value={option.componentType}
      disabled={isDisabled}
      onSelect={() => onPick(option)}
      aria-busy={isPending}
      className="items-start gap-2"
      data-testid={`tool-catalog-option-${option.componentType}`}
    >
      <ForwardedIconComponent
        name={isPending ? "Loader2" : component.icon || "Hammer"}
        className={cn("mt-0.5 h-4 w-4 shrink-0", isPending && "animate-spin")}
        aria-hidden="true"
      />
      <div className="flex min-w-0 flex-1 flex-col">
        <span className="truncate text-sm" title={component.display_name}>
          {component.display_name}
        </span>
        {component.description && (
          <span
            className="line-clamp-2 text-xs text-muted-foreground [overflow-wrap:anywhere]"
            title={component.description}
          >
            {component.description}
          </span>
        )}
        {option.isWired && (
          <span className="text-xs text-muted-foreground">
            {t("toolCatalog.alreadyWired")}
          </span>
        )}
        {isPending && (
          <span className="sr-only">{t("toolCatalog.loadingActions")}</span>
        )}
      </div>
    </CommandItem>
  );
}
