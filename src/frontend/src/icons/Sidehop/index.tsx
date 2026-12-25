import React, { forwardRef } from "react";
import SvgSidehop from "./SidehopIcon";

export const SidehopIcon = forwardRef<
  SVGSVGElement,
  React.PropsWithChildren<{}>
>((props, ref) => {
  return <SvgSidehop ref={ref} {...props} />;
});
