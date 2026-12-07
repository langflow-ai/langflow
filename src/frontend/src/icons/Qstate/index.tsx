import { forwardRef, type SVGProps } from "react";
import Qstate from "./Qstate";

type QstateIconProps = SVGProps<SVGSVGElement> & {
  isDark?: boolean;
};

// The mark is drawn on its own dark tile, so one drawing reads on both light and
// dark backgrounds and isDark is accepted but not needed.
export const QstateIcon = forwardRef<SVGSVGElement, QstateIconProps>(
  ({ isDark: _isDark, ...props }, ref) => <Qstate ref={ref} {...props} />,
);
