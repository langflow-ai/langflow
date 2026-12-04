import { forwardRef, type SVGProps } from "react";
import Kudosity from "./Kudosity";

type KudosityIconProps = SVGProps<SVGSVGElement> & {
  isDark?: boolean;
};

export const KudosityIcon = forwardRef<SVGSVGElement, KudosityIconProps>(
  ({ isDark: _isDark, ...props }, ref) => <Kudosity ref={ref} {...props} />,
);
