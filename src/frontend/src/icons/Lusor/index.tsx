import { forwardRef, type SVGProps } from "react";
import SvgLusor from "./Lusor";

type LusorIconProps = SVGProps<SVGSVGElement> & {
  isDark?: boolean;
};

export const LusorIcon = forwardRef<SVGSVGElement, LusorIconProps>(
  (props, ref) => <SvgLusor ref={ref} {...props} />,
);
