import { forwardRef, type SVGProps } from "react";
import SvgTheGridAI from "./TheGridAIIcon";

type TheGridAIIconProps = SVGProps<SVGSVGElement> & {
  isDark?: boolean;
};

export const TheGridAIIcon = forwardRef<SVGSVGElement, TheGridAIIconProps>(
  ({ isDark: _isDark, ...props }, ref) => <SvgTheGridAI ref={ref} {...props} />,
);
