import { forwardRef, type SVGProps } from "react";
import SvgHopscotch from "./HopscotchIcon";

type HopscotchIconProps = SVGProps<SVGSVGElement> & {
  isDark?: boolean;
};

export const HopscotchIcon = forwardRef<SVGSVGElement, HopscotchIconProps>(
  ({ isDark: _isDark, ...props }, ref) => <SvgHopscotch ref={ref} {...props} />,
);
