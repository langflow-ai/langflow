import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import AlertDropdown from "@/alerts/alertDropDown";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import ShadTooltip from "@/components/common/shadTooltipComponent";
import { Button } from "@/components/ui/button";
import useAlertStore from "@/stores/alertStore";

/** The notifications bell: shared by the app header and the app shell's top bar. */
export default function NotificationsButton() {
  const { t } = useTranslation();
  const notificationCenter = useAlertStore((state) => state.notificationCenter);
  const [active, setActive] = useState(false);
  const notificationRef = useRef<HTMLButtonElement | null>(null);
  const notificationContentRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    function handleClickOutside(event: MouseEvent) {
      const target = event.target as Node;
      if (
        !notificationRef.current?.contains(target) &&
        !notificationContentRef.current?.contains(target)
      ) {
        setActive(false);
      }
    }
    document.addEventListener("mousedown", handleClickOutside);
    return () => document.removeEventListener("mousedown", handleClickOutside);
  }, []);

  const badgeClass = notificationCenter
    ? "absolute h-1 w-1 rounded-full bg-destructive right-[0.3rem] top-[5px]"
    : "hidden";

  return (
    <AlertDropdown
      notificationRef={notificationContentRef}
      onClose={() => setActive(false)}
    >
      <ShadTooltip
        content={t("header.notifications")}
        side="bottom"
        ariaDescribedBy={undefined}
      >
        <AlertDropdown onClose={() => setActive(false)}>
          <Button
            ref={notificationRef}
            unstyled
            aria-label={t("header.notifications")}
            onClick={() => setActive((previous) => !previous)}
            data-testid="notification_button"
          >
            <div className="hit-area-hover group relative items-center rounded-md px-2 py-2 text-muted-foreground">
              <span className={badgeClass} />
              <ForwardedIconComponent
                name="Bell"
                className={`side-bar-button-size h-4 w-4 ${
                  active
                    ? "text-primary"
                    : "text-muted-foreground group-hover:text-primary"
                }`}
                strokeWidth={2}
              />
              <span className="hidden whitespace-nowrap">
                {t("header.notificationsLabel")}
              </span>
            </div>
          </Button>
        </AlertDropdown>
      </ShadTooltip>
    </AlertDropdown>
  );
}
