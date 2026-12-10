import { AccountMenu } from "@/components/core/appHeaderComponent/components/AccountMenu";

export function CustomAccountMenu({
  variant,
}: {
  variant?: "header" | "sidebar";
} = {}) {
  return <AccountMenu variant={variant} />;
}

export default CustomAccountMenu;
