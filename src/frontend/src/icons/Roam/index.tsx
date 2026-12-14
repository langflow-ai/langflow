import { forwardRef, type SVGProps } from "react";
import Roam from "./Roam";

type RoamIconProps = SVGProps<SVGSVGElement> & {
  isDark?: boolean;
};

// Roam's logo is a light mark on its own dark tile, so one drawing reads on both
// light and dark backgrounds and isDark is accepted but not needed.
export const RoamIcon = forwardRef<SVGSVGElement, RoamIconProps>(
  ({ isDark: _isDark, ...props }, ref) => <Roam ref={ref} {...props} />,
);
