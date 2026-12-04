import { forwardRef, type SVGProps } from "react";
import SvgMorse from "./MorseIcon";

type MorseIconProps = SVGProps<SVGSVGElement> & {
  isDark?: boolean;
};

export const MorseIcon = forwardRef<SVGSVGElement, MorseIconProps>(
  (props, ref) => <SvgMorse ref={ref} {...props} />,
);
