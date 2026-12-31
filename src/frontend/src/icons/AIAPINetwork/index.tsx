import { forwardRef, type SVGProps } from "react";
import SvgAIAPINetwork from "./AIAPINetworkIcon";

type AIAPINetworkIconProps = SVGProps<SVGSVGElement> & {
  isDark?: boolean;
};

export const AIAPINetworkIcon = forwardRef<
  SVGSVGElement,
  AIAPINetworkIconProps
>(({ isDark: _isDark, ...props }, ref) => (
  <SvgAIAPINetwork ref={ref} {...props} />
));
