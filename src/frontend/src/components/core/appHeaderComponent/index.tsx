import { useTranslation } from "react-i18next";
import ModelProviderCount from "@/components/common/modelProviderCountComponent";
import { Button } from "@/components/ui/button";
import { Separator } from "@/components/ui/separator";
import CustomAccountMenu from "@/customization/components/custom-AccountMenu";
import CustomHeaderLogo from "@/customization/components/custom-header-logo";
import { CustomOrgSelector } from "@/customization/components/custom-org-selector";
import { useCustomNavigate } from "@/customization/hooks/use-custom-navigate";
import useTheme from "@/customization/hooks/use-custom-theme";
import FlowMenu from "./components/FlowMenu";
import NotificationsButton from "./components/NotificationsButton";

export default function AppHeader(): JSX.Element {
  const { t } = useTranslation();
  const navigate = useCustomNavigate();
  // The canvas mounts its own header instance, so reading the path at render
  // is enough (and keeps the header usable outside a router).
  const onCanvas = window.location.pathname.includes("/flow/");
  useTheme();

  return (
    <header
      className={`z-10 flex h-[48px] w-full items-center justify-between pr-5 pl-2.5 dark:bg-background ${
        // Only the canvas keeps a rule under the header; elsewhere it floats.
        onCanvas ? "border-b" : ""
      }`}
      data-testid="app-header"
    >
      {/* Left Section */}
      <div
        className={`z-30 flex shrink-0 items-center gap-2`}
        data-testid="header_left_section_wrapper"
      >
        <Button
          unstyled
          onClick={() => navigate("/")}
          className="mr-1 flex h-8 w-8 items-center justify-center"
          data-testid="icon-ChevronLeft"
          aria-label={t("header.home")}
        >
          <CustomHeaderLogo className="h-5 w-5" />
        </Button>
        <CustomOrgSelector />
      </div>

      {/* Middle Section */}
      <div className="absolute left-1/2 -translate-x-1/2">
        <FlowMenu />
      </div>

      {/* Right Section */}
      <div
        className={`relative left-3 z-30 flex shrink-0 items-center gap-3`}
        data-testid="header_right_section_wrapper"
      >
        {false && <ModelProviderCount />}
        <NotificationsButton />
        <Separator
          orientation="vertical"
          className="my-auto h-7 dark:border-border"
        />

        <div className="flex">
          <CustomAccountMenu />
        </div>
      </div>
    </header>
  );
}
