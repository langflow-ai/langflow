import { forwardRef, type SVGProps } from "react";
import Fidem from "./Fidem";

type FidemIconProps = SVGProps<SVGSVGElement> & {
  isDark?: boolean;
};

// The white mark sits on its own navy tile, so one drawing reads on
// both light and dark backgrounds and isDark is accepted but not needed.
export const FidemIcon = forwardRef<SVGSVGElement, FidemIconProps>(
  ({ isDark: _isDark, ...props }, ref) => <Fidem ref={ref} {...props} />,
);
