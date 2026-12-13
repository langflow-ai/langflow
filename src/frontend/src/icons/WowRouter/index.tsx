import type React from "react";
import { forwardRef } from "react";
import SvgWowRouter from "./WowRouterIcon";

export const WowRouterIcon = forwardRef<
  SVGSVGElement,
  React.PropsWithChildren<{}>
>((props, ref) => {
  return <SvgWowRouter ref={ref} {...props} />;
});
