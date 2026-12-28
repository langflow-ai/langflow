import type { ModelOption } from "../types";
import { providerNamesMatch } from "./provider-identity";

type ModelIdentity = Pick<ModelOption, "name"> &
  Partial<Pick<ModelOption, "provider">>;

/**
 * Match structured model values by provider and name. Older flows may not
 * include a provider, so those values retain the legacy name-only behavior.
 */
export const matchesModelIdentity = (
  option: ModelIdentity,
  saved: ModelIdentity,
): boolean =>
  option.name === saved.name &&
  (!saved.provider ||
    (!!option.provider && providerNamesMatch(option.provider, saved.provider)));

/**
 * The option that may stand in for a saved model that can no longer be used:
 * only one from the same provider. Any other provider would receive the flow's
 * messages without the user having picked it (LE-3716).
 */
export const findSameProviderOption = <T extends { provider?: string }>(
  options: T[],
  saved: { provider?: string },
): T | undefined =>
  options.find(
    (option) =>
      !!option.provider &&
      !!saved.provider &&
      providerNamesMatch(option.provider, saved.provider),
  );
