import React, { forwardRef } from "react";
import NextPlaidIconSVG from "./NextPlaidIcon";

export const NextPlaidIcon = forwardRef<
  SVGSVGElement,
  React.PropsWithChildren<object>
>((props, ref) => {
  return <NextPlaidIconSVG ref={ref} {...props} />;
});

export default NextPlaidIcon;
