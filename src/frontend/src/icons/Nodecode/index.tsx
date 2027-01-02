import { forwardRef, type SVGProps } from "react";
import SvgNodecode from "./NodecodeIcon";

type NodecodeIconProps = SVGProps<SVGSVGElement> & {
  isDark?: boolean;
};

export const NodecodeIcon = forwardRef<SVGSVGElement, NodecodeIconProps>(
  ({ isDark: _isDark, ...props }, ref) => <SvgNodecode ref={ref} {...props} />,
);
