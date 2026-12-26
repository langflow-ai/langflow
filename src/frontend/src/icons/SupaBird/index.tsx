import { forwardRef, type SVGProps } from "react";
import SvgSupaBird from "./SupaBirdIcon";

type SupaBirdIconProps = SVGProps<SVGSVGElement> & {
  isDark?: boolean;
};

export const SupaBirdIcon = forwardRef<SVGSVGElement, SupaBirdIconProps>(
  ({ isDark: _isDark, ...props }, ref) => <SvgSupaBird ref={ref} {...props} />,
);
