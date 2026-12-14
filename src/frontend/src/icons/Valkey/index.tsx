import type React from "react";
import { forwardRef } from "react";
import SvgValkey from "./Valkey";

export const ValkeyIcon = forwardRef<
  SVGSVGElement,
  React.PropsWithChildren<{}>
>((props, ref) => {
  return <SvgValkey ref={ref} {...props} />;
});
