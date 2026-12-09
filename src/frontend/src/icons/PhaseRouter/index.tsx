import { forwardRef, type SVGProps } from "react";
import SvgPhaseRouter from "./PhaseRouterIcon";

type PhaseRouterIconProps = SVGProps<SVGSVGElement> & {
  isDark?: boolean;
};

export const PhaseRouterIcon = forwardRef<SVGSVGElement, PhaseRouterIconProps>(
  (props, ref) => <SvgPhaseRouter ref={ref} {...props} />,
);
