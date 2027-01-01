import { forwardRef, type SVGProps } from "react";
import SvgXindu from "./XinduIcon";

type XinduIconProps = SVGProps<SVGSVGElement> & {
  isDark?: boolean;
};

export const XinduIcon = forwardRef<SVGSVGElement, XinduIconProps>(
  ({ isDark: _isDark, ...props }, ref) => <SvgXindu ref={ref} {...props} />,
);
