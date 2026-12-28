import { forwardRef, type SVGProps } from "react";
import Spicrawl from "./Spicrawl";

type SpicrawlIconProps = SVGProps<SVGSVGElement> & {
  isDark?: boolean;
};

// The mark is drawn in the current text colour, so it follows the theme on its
// own and isDark is accepted but not needed.
export const SpicrawlIcon = forwardRef<SVGSVGElement, SpicrawlIconProps>(
  ({ isDark: _isDark, ...props }, ref) => <Spicrawl ref={ref} {...props} />,
);
