import { forwardRef, type SVGProps } from "react";
import SvgHailuo from "./HailuoIcon";

type HailuoIconProps = SVGProps<SVGSVGElement> & {
  isDark?: boolean;
};

export const HailuoIcon = forwardRef<SVGSVGElement, HailuoIconProps>(
  ({ isDark: _isDark, ...props }, ref) => <SvgHailuo ref={ref} {...props} />,
);
