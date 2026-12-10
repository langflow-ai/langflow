import { forwardRef, type SVGProps } from "react";
import SvgScaleway from "./ScalewayIcon";

type ScalewayIconProps = SVGProps<SVGSVGElement> & {
  isDark?: boolean;
};

export const ScalewayIcon = forwardRef<SVGSVGElement, ScalewayIconProps>(
  ({ isDark: _isDark, ...props }, ref) => <SvgScaleway ref={ref} {...props} />,
);
