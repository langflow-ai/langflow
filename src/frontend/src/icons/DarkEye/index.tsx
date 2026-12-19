import { forwardRef, type SVGProps } from "react";
import DarkEye from "./DarkEye";

type DarkEyeIconProps = SVGProps<SVGSVGElement> & {
  isDark?: boolean;
};

// The logo is a bitmap with its own colours and a transparent background, so it
// reads on both light and dark backgrounds and isDark is accepted but not needed.
export const DarkEyeIcon = forwardRef<SVGSVGElement, DarkEyeIconProps>(
  ({ isDark: _isDark, ...props }, ref) => <DarkEye ref={ref} {...props} />,
);
