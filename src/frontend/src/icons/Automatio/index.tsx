import { forwardRef, type SVGProps } from "react";
import Automatio from "./Automatio";

type AutomatioIconProps = SVGProps<SVGSVGElement> & {
  isDark?: boolean;
};

// The mark carries its own colours, so one drawing reads on both light and dark
// backgrounds and isDark is accepted but not needed.
export const AutomatioIcon = forwardRef<SVGSVGElement, AutomatioIconProps>(
  ({ isDark: _isDark, ...props }, ref) => <Automatio ref={ref} {...props} />,
);
