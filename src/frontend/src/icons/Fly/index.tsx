import type React from "react";
import { forwardRef } from "react";
import SvgFly from "./Fly";

export const FlyIcon = forwardRef<
  SVGSVGElement,
  React.PropsWithChildren<{ isDark?: boolean }>
>((props, ref) => {
  return <SvgFly ref={ref} {...props} />;
});
