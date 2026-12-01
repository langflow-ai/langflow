import { forwardRef, type SVGProps } from "react";
import Taplio from "./Taplio";

type TaplioIconProps = SVGProps<SVGSVGElement> & {
  isDark?: boolean;
};

// The mark is white on its own blue tile, so one drawing reads on both light
// and dark backgrounds and isDark is accepted but not needed.
export const TaplioIcon = forwardRef<SVGSVGElement, TaplioIconProps>(
  ({ isDark: _isDark, ...props }, ref) => <Taplio ref={ref} {...props} />,
);
