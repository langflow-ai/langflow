import type React from "react";
import { forwardRef } from "react";
import SvgSidehop from "./SidehopIcon";

export const SidehopIcon = forwardRef<
  SVGSVGElement,
  React.SVGProps<SVGSVGElement> & { isDark?: boolean }
>((props, ref) => {
  return <SvgSidehop ref={ref} {...props} />;
});
