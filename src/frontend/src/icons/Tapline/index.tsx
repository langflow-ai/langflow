import { forwardRef, type SVGProps } from "react";
import Tapline from "./Tapline";

type TaplineIconProps = SVGProps<SVGSVGElement> & {
  isDark?: boolean;
};

// The mark is a dark glyph on its own brand-coloured tile, so one drawing reads
// on both light and dark backgrounds and isDark is accepted but not needed.
export const TaplineIcon = forwardRef<SVGSVGElement, TaplineIconProps>(
  ({ isDark: _isDark, ...props }, ref) => <Tapline ref={ref} {...props} />,
);
