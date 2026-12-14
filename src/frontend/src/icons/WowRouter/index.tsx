import { forwardRef, type SVGProps } from "react";
import SvgWowRouter from "./WowRouterIcon";

type WowRouterIconProps = SVGProps<SVGSVGElement> & {
  isDark?: boolean;
};

export const WowRouterIcon = forwardRef<SVGSVGElement, WowRouterIconProps>(
  ({ isDark: _isDark, ...props }, ref) => <SvgWowRouter ref={ref} {...props} />,
);
